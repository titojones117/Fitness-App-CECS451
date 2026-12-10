import json
import hmac
from pathlib import Path
from auth import create_user, authenticate

import jsonschema
import streamlit as st
from google import genai

CONFIG_PATH = Path(__file__).with_name("onboarding_config.json")
EXERCISE_CATALOG_PATH = Path(__file__).with_name("exercise_catalog.json")
GEMINI_INSTRUCTIONS_PATH = Path(__file__).with_name("gemini_instructions.txt")
RESPONSE_SCHEMA_PATH = Path(__file__).with_name("workout_response_schema.json")

EQUIPMENT_OPTIONS = {
    "Bodyweight only": set(),
    "Bodyweight and dumbbells": {"dumbbells"},
    "Bodyweight and gym machines": {"gym_machines"},
    "Bodyweight, dumbbells, and gym machines": {"dumbbells", "gym_machines"},
}
MACHINE_EQUIPMENT_SELECTIONS = {
    label for label, tags in EQUIPMENT_OPTIONS.items() if "gym_machines" in tags
}
MAX_GENERATION_ATTEMPTS = 2


class PlanRequirementError(ValueError):
    """Gemini returned a valid plan that breaks a selection-specific requirement."""


def load_onboarding_config():
    with CONFIG_PATH.open(encoding="utf-8") as config_file:
        return json.load(config_file)


def load_exercise_catalog():
    with EXERCISE_CATALOG_PATH.open(encoding="utf-8") as catalog_file:
        exercise_catalog = json.load(catalog_file)

    if not isinstance(exercise_catalog, list):
        raise ValueError("The exercise catalog must be a JSON array.")

    for exercise in exercise_catalog:
        if not isinstance(exercise, dict):
            raise ValueError("An exercise catalog entry must be a JSON object.")
        exercise_equipment = exercise.get("equipment")
        if not isinstance(exercise_equipment, list) or not all(
            isinstance(item, str) for item in exercise_equipment
        ):
            raise ValueError("An exercise catalog entry has invalid equipment.")

    return exercise_catalog


def filter_eligible_exercises(exercise_catalog, equipment_selection):
    allowed_equipment = EQUIPMENT_OPTIONS.get(equipment_selection)
    if allowed_equipment is None:
        raise ValueError("The selected equipment is not supported.")
    return [
        exercise
        for exercise in exercise_catalog
        if set(exercise["equipment"]).issubset(allowed_equipment)
    ]


def prepare_gemini_request(onboarding_data, eligible_exercises):
    with GEMINI_INSTRUCTIONS_PATH.open(encoding="utf-8") as instructions_file:
        instructions = instructions_file.read()
    if not instructions.strip():
        raise ValueError("The generation instructions are empty.")

    with RESPONSE_SCHEMA_PATH.open(encoding="utf-8") as schema_file:
        response_schema = json.load(schema_file)
    if not isinstance(response_schema, dict) or not response_schema:
        raise ValueError("The response schema must be a nonempty JSON object.")

    return {
        "instructions": instructions,
        "input": {
            "user_selections": onboarding_data,
            "eligible_exercises": eligible_exercises,
        },
        "response_schema": response_schema,
    }


def resolve_workout_display(plan, exercise_catalog):
    catalog_by_id = {exercise["id"]: exercise for exercise in exercise_catalog}
    display_workouts = []
    for workout in plan["workouts"]:
        rows = []
        for exercise in workout["exercises"]:
            catalog_exercise = catalog_by_id[exercise["exercise_id"]]
            reps = str(exercise["reps"])
            if catalog_exercise["reps_per_side"]:
                reps += " per side"
            rows.append({
                "Exercise": catalog_exercise["name"],
                "Sets": exercise["sets"],
                "Reps": reps,
            })
        display_workouts.append({
            "workout_number": workout["workout_number"],
            "title": workout["title"],
            "estimated_duration_minutes": workout["estimated_duration_minutes"],
            "exercises": rows,
        })
    return display_workouts


def generate_workout_plan(prepared_request):
    with genai.Client(api_key=st.secrets["GEMINI_API_KEY"]) as client:
        response = client.interactions.create(
            model=st.secrets["GEMINI_MODEL"],
            system_instruction=prepared_request["instructions"],
            input=json.dumps(prepared_request["input"], ensure_ascii=False),
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": prepared_request["response_schema"],
            },
        )

    raw_response = response.output_text
    if not isinstance(raw_response, str) or not raw_response.strip():
        raise ValueError("Gemini returned no text.")
    plan = json.loads(raw_response)
    jsonschema.validate(instance=plan, schema=prepared_request["response_schema"])

    eligible_exercises = prepared_request["input"]["eligible_exercises"]
    eligible_ids = {exercise["id"] for exercise in eligible_exercises}
    for workout in plan["workouts"]:
        workout["exercises"] = [
            exercise for exercise in workout["exercises"]
            if exercise["exercise_id"] in eligible_ids
        ]

    # Checked before empty workouts are dropped, so an emptied workout fails the attempt.
    user_selections = prepared_request["input"]["user_selections"]
    if user_selections["equipment"] in MACHINE_EQUIPMENT_SELECTIONS:
        if len(plan["workouts"]) != user_selections["workouts_per_week"]:
            raise PlanRequirementError("Gemini returned the wrong number of workouts.")
        machine_ids = {
            exercise["id"] for exercise in eligible_exercises
            if "gym_machines" in exercise["equipment"]
        }
        for workout in plan["workouts"]:
            if not any(
                exercise["exercise_id"] in machine_ids
                for exercise in workout["exercises"]
            ):
                raise PlanRequirementError(
                    "A workout is missing an eligible gym-machine exercise."
                )

    plan["workouts"] = [workout for workout in plan["workouts"] if workout["exercises"]]
    if not plan["workouts"]:
        raise ValueError("Gemini returned no usable workouts.")

    return {
        "plan": plan,
        "raw_response": raw_response,
        "user_selections": prepared_request["input"]["user_selections"],
    }


onboarding_config = load_onboarding_config()
st.set_page_config(page_title="Fitness App")
st.title("Fitness App")

if "logged_in" not in st.session_state:
    st.session_state.logged_in = False

if "username" not in st.session_state:
    st.session_state.username = None


if not st.session_state.logged_in:
    login_tab, signup_tab = st.tabs(["Login", "Create Account"])

    with login_tab:
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")

        if st.button("Login"):
            if authenticate(username, password):
                st.session_state.logged_in = True
                st.session_state.username = username
                st.rerun()
            else:
                st.error("Invalid username or password")

    with signup_tab:
        new_username = st.text_input("Create username")
        new_password = st.text_input("Create password", type="password")
        confirm_password = st.text_input("Confirm password", type="password")

        if st.button("Create Account"):
            if new_password != confirm_password:
                st.error("Passwords do not match")
            elif create_user(new_username, new_password):
                st.success("Account created. Please log in.")
            else:
                st.error("Username already exists")

    st.stop()

st.sidebar.write(f"Logged in as {st.session_state.username}")

if st.sidebar.button("Logout"):
    st.session_state.logged_in = False
    st.session_state.username = None
    st.rerun()

st.header(onboarding_config["title"])
fields = onboarding_config["fields"]

with st.form("onboarding_form"):
    onboarding_data = {
        key: st.selectbox(
            field["label"],
            field["options"],
            index=None,
            help=field.get("help"),
        )
        for key, field in fields.items()
    }
    submitted = st.form_submit_button("Generate workout plan")

if submitted:
    missing_fields = [
        field["label"]
        for key, field in fields.items()
        if field["required"] and onboarding_data[key] is None
    ]
    if missing_fields:
        st.error("Select an option for: " + ", ".join(missing_fields) + ".")
    else:
        try:
            exercise_catalog = load_exercise_catalog()
            eligible_exercises = filter_eligible_exercises(
                exercise_catalog, onboarding_data["equipment"]
            )
        except (OSError, ValueError):
            st.error(
                "Unable to load the exercise catalog. Please try again or contact the team."
            )
        else:
            try:
                prepared_request = prepare_gemini_request(
                    onboarding_data, eligible_exercises
                )
            except (OSError, ValueError):
                st.error(
                    "Unable to prepare the Gemini request. "
                    "Please try again or contact the team."
                )
            else:
                st.session_state.onboarding_data = onboarding_data
                st.session_state.eligible_exercises = eligible_exercises
                st.session_state.prepared_request = prepared_request
                attempts = (
                    MAX_GENERATION_ATTEMPTS
                    if onboarding_data["equipment"] in MACHINE_EQUIPMENT_SELECTIONS
                    else 1
                )
                try:
                    with st.spinner("Generating your workout plan..."):
                        for attempt in range(1, attempts + 1):
                            try:
                                generation_result = generate_workout_plan(prepared_request)
                            except PlanRequirementError:
                                if attempt == attempts:
                                    raise
                            else:
                                break
                        generation_result["display_workouts"] = resolve_workout_display(
                            generation_result["plan"], eligible_exercises
                        )
                except PlanRequirementError:
                    st.error(
                        "Gemini could not produce a plan with a gym-machine exercise in "
                        "every workout and the requested number of workouts. "
                        "Any previous plan is still shown below. Please try again."
                    )
                except (ValueError, jsonschema.ValidationError, jsonschema.SchemaError):
                    st.error(
                        "Gemini did not return a usable workout plan. Please try again."
                    )
                except Exception:
                    st.error(
                        "Unable to generate a workout plan. "
                        "Please try again or contact the team."
                    )
                else:
                    st.session_state.generation_result = generation_result
                    st.success("Workout plan generated.")

if "generation_result" in st.session_state:
    generation_result = st.session_state.generation_result
    st.subheader("Your workout plan")
    st.caption("Last successful generation. These selections belong to the plan shown below.")
    selections = generation_result["user_selections"]
    st.write(f"Goal: {selections['goal']}")
    st.write(f"Equipment: {selections['equipment']}")
    st.write(f"Requested workouts per week: {selections['workouts_per_week']}")
    st.write(
        "Session-length preference: approximately "
        f"{selections['session_length_minutes']} minutes"
    )

    # Resolve results created before the readable view was added, without generating again.
    if "display_workouts" not in generation_result:
        try:
            display_workouts = resolve_workout_display(
                generation_result["plan"], load_exercise_catalog()
            )
        except (OSError, ValueError, KeyError, TypeError):
            st.error(
                "Unable to display workout details. "
                "Please try again or contact the team."
            )
        else:
            generation_result = {**generation_result, "display_workouts": display_workouts}
            st.session_state.generation_result = generation_result

    if "display_workouts" in generation_result:
        display_workouts = generation_result["display_workouts"]
        st.markdown("**Weekly overview**")
        st.table([
            {
                "Workout": f"Workout {workout['workout_number']}",
                "Title": workout["title"],
                "Approximate minutes": workout["estimated_duration_minutes"],
            }
            for workout in display_workouts
        ], hide_index=True)
        st.caption("Durations are approximate labels, not calculated completion times.")
        for workout in display_workouts:
            with st.expander(
                f"Workout {workout['workout_number']} \u2014 {workout['title']} \u2014 "
                f"approximately {workout['estimated_duration_minutes']} minutes",
                expanded=False,
            ):
                st.table(workout["exercises"], hide_index=True)

with st.expander("Diagnostics", expanded=False):
    if "onboarding_data" in st.session_state:
        with st.expander("Submitted onboarding JSON", expanded=False):
            st.code(
                json.dumps(st.session_state.onboarding_data, indent=2, ensure_ascii=False),
                language="json",
            )

    if "prepared_request" in st.session_state:
        st.markdown("**Prepared Gemini request (last prepared submission)**")
        st.info(
            "These are the inputs for the last prepared request. "
            "This preview does not indicate that generation succeeded."
        )
        prepared_request = st.session_state.prepared_request
        with st.expander("Gemini instructions", expanded=False):
            st.code(prepared_request["instructions"], language="text")
        with st.expander("Input JSON", expanded=False):
            st.code(
                json.dumps(prepared_request["input"], indent=2, ensure_ascii=False),
                language="json",
            )
        with st.expander("Response schema", expanded=False):
            st.code(
                json.dumps(prepared_request["response_schema"], indent=2, ensure_ascii=False),
                language="json",
            )

    if "generation_result" in st.session_state:
        generation_result = st.session_state.generation_result
        st.markdown("**Original Gemini response (last successful generation)**")
        st.caption(
            "The download preserves Gemini's original JSON. The displayed plan excludes "
            "exercises unavailable for these selections."
        )
        st.download_button(
            "Download Gemini response (.json)",
            data=generation_result["raw_response"].encode("utf-8"),
            file_name="gemini_response.json",
            mime="application/json",
            on_click="ignore",
        )

    st.markdown("**Connection diagnostics**")
    if st.button("Test interaction"):
        st.info("Button interaction works. No AI request was made.")

    if st.button("Test AI connection"):
        st.session_state.pop("ai_test_result", None)

        try:
            with st.spinner("Waiting for Gemini..."):
                with genai.Client(
                    api_key=st.secrets["GEMINI_API_KEY"]
                ) as client:
                    response = client.interactions.create(
                        model=st.secrets["GEMINI_MODEL"],
                        input=(
                            "This is a software connection test. "
                            "Reply with exactly: Gemini connection successful."
                        ),
                        generation_config={"max_output_tokens": 256},
                    )

            if response.output_text:
                st.session_state.ai_test_result = response.output_text
            else:
                st.warning("The request completed without a text response.")

        except Exception:
            st.error(
                "The AI connection test failed. Check the configured API key, "
                "model name, and available quota."
            )

    if "ai_test_result" in st.session_state:
        st.write(st.session_state.ai_test_result)
