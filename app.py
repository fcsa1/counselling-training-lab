# app.py
import os
import json
from datetime import datetime
import requests
import streamlit as st
from dotenv import load_dotenv
from openai import OpenAI

from prompts import (
    MODALITIES,
    CLIENT_PERSONAS,
    build_mode1_prompt,
    build_mode2_prompt,
    build_mode3_prompt,
)

# 1. Load API keys & Instructor PIN (Local .env first, then Streamlit Cloud Secrets)
load_dotenv("openrouterAPI.env")


def _get_secret(key_name: str, default: str = "") -> str:
    val = os.getenv(key_name)
    if val:
        return val
    try:
        return st.secrets.get(key_name, default)
    except Exception:
        return default


openrouter_key = _get_secret("OPENROUTER_API_KEY")
ollama_key = _get_secret("OLLAMA_API_KEY")
instructor_pin = _get_secret("INSTRUCTOR_PIN", "2026")

st.set_page_config(
    page_title="Counselling Training Lab",
    page_icon="🧠",
    layout="wide",
)


# 2. Build Prioritized Model Pool: Ollama Cloud First -> OpenRouter ZDR Cheapest-First
@st.cache_data(ttl=3600, show_spinner=False)
def get_prioritized_models(max_output_price_per_m=0.50):
    ollama_models = []
    if ollama_key:
        ollama_models = [
            "ollama/deepseek-v3.2",
            "ollama/gemma4:31b",
            "ollama/glm-5.3-flash",
            "ollama/gpt-oss:120b",
        ]

    or_base = "https://openrouter.ai"
    fallback_or = [
        "openrouter/deepseek/deepseek-v4.1-flash",
        "openrouter/z-ai/glm-5.3-flash",
    ]
    or_models = []
    try:
        zdr_resp = requests.get(or_base + "/api/v1/endpoints/zdr", timeout=8)
        models_resp = requests.get(or_base + "/api/v1/models", timeout=8)
        if zdr_resp.status_code == 200 and models_resp.status_code == 200:
            zdr_ids = {item.get("model_id") for item in zdr_resp.json().get("data", [])}
            safe = []
            for m in models_resp.json().get("data", []):
                m_id = m.get("id", "")
                if m_id not in zdr_ids:
                    continue
                arch = m.get("architecture", {})
                if "text" not in arch.get("output_modalities", ["text"]):
                    continue
                pricing = m.get("pricing", {})
                out_price_per_m = float(pricing.get("completion", 0)) * 1_000_000
                if out_price_per_m <= max_output_price_per_m:
                    safe.append((out_price_per_m, f"openrouter/{m_id}"))
            safe.sort(key=lambda x: x[0])
            or_models = [m_id for _, m_id in safe]
    except Exception:
        pass

    if not or_models:
        or_models = fallback_or

    return ollama_models + or_models


# 3. Single-Provider Execution Helper
def _send_single_request(messages, prefixed_model_id, or_fallbacks=None, json_mode=False):
    temp = 0.6 if not json_mode else 0.2

    if prefixed_model_id.startswith("ollama/"):
        if not ollama_key:
            raise RuntimeError("OLLAMA_API_KEY not configured")
        raw_model = prefixed_model_id.replace("ollama/", "", 1)
        client = OpenAI(
            base_url="https://ollama.com" + "/v1",
            api_key=ollama_key,
        )
        response = client.chat.completions.create(
            model=raw_model,
            messages=messages,
            temperature=temp,
        )
        return response.choices[0].message.content

    if not openrouter_key:
        raise RuntimeError("OPENROUTER_API_KEY not configured")

    or_base = "https://openrouter.ai"
    client = OpenAI(
        base_url=or_base + "/api/v1",
        api_key=openrouter_key,
        default_headers={
            "HTTP-Referer": "https://counselling-training-lab.local",
            "X-Title": "Counselling Training Lab",
        },
    )
    raw_model = prefixed_model_id.replace("openrouter/", "", 1)
    extra = {"provider": {"zdr": True}}
    if or_fallbacks and len(or_fallbacks) > 1:
        extra["models"] = or_fallbacks[:3]

    kwargs = {
        "model": raw_model,
        "messages": messages,
        "temperature": temp,
        "extra_body": extra,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    response = client.chat.completions.create(**kwargs)
    return response.choices[0].message.content


# 4. Automatic Router: Ollama Cloud First -> OpenRouter ZDR (Direct to OpenRouter for JSON)
def call_llm(messages, primary_model_id, model_pool=None, json_mode=False):
    pool = model_pool or [primary_model_id]
    or_fallbacks = [
        m.replace("openrouter/", "", 1)
        for m in pool
        if m.startswith("openrouter/")
    ]

    candidates = [primary_model_id] + [m for m in pool if m != primary_model_id]
    if json_mode:
        candidates = [m for m in candidates if m.startswith("openrouter/")]

    last_error = None
    for candidate in candidates:
        if candidate.startswith("openrouter/"):
            content = _send_single_request(
                messages,
                candidate,
                or_fallbacks=or_fallbacks,
                json_mode=json_mode,
            )
            return content, candidate
        try:
            content = _send_single_request(
                messages,
                candidate,
                json_mode=json_mode,
            )
            return content, candidate
        except Exception as e:
            last_error = e
            continue

    raise last_error or RuntimeError("No eligible LLM provider available.")


# 5. Session State Initialization
if "messages" not in st.session_state:
    st.session_state.messages = []
if "case_formulation" not in st.session_state:
    st.session_state.case_formulation = None
if "supervisor_report" not in st.session_state:
    st.session_state.supervisor_report = None
if "consent_accepted" not in st.session_state:
    st.session_state.consent_accepted = False

# 6. Top Safety & Privacy Banner (Always Visible)
st.warning(
    "**Educational Simulation Notice & Crisis Resources (Alberta, Canada):** This tool is an AI training environment for graduate counselling students, not clinical therapy. "
    "No conversations are stored on a server—download your Client File at the end of your session to save your progress. "
    "If you or someone you know is in crisis, contact the suicide and crisis hotline, call **1-877-303-2642** (Alberta Mental Health Help Line), or contact emergency services."
)

# 7. Educational Consent Gate
if not st.session_state.consent_accepted:
    st.title("🧠 Counselling Training Lab")
    st.markdown(
        "* **Privacy & FOIP Compliance:** All AI calls run with **Zero Data Retention (ZDR)** enabled. Your transcript exists only in your browser's temporary memory until you close the tab.\n"
        "* **Longitudinal Practice:** At the end of a session, generate your **Supervisor Feedback & Case Formulation** and download your personal `.json` Client File to upload in future sessions.\n"
        "* **Appropriate Use:** Avoid entering real third-party client names or identifying personal health information (PHI)."
    )
    if st.button("I Understand & Consent to Begin Training", type="primary"):
        st.session_state.consent_accepted = True
        st.rerun()
    st.stop()
# 8. Sidebar Controls
with st.sidebar:
    st.header("⚙️ Lab Configuration")

    mode = st.radio(
        "Select Training Stage:",
        [
            "Mode 1: Modality Modeling (AI = Therapist)",
            "Mode 2: Deliberate Practice (AI = Client)",
            "Mode 3: Clinical Supervisor & Case File",
        ],
    )

    st.divider()

    # Mode-Specific Settings
    selected_modality = "Person-Centered (Rogerian)"
    custom_modality_guidelines = ""
    active_persona = None

    if "Mode 1" in mode or "Mode 3" in mode:
        modality_options = list(MODALITIES.keys()) + ["➕ Custom Modality"]
        chosen_mod = st.selectbox(
            "Target Therapeutic Modality:",
            modality_options,
        )
        if chosen_mod == "➕ Custom Modality":
            with st.expander("Build Custom Modality", expanded=True):
                selected_modality = st.text_input(
                    "Modality Name",
                    value="Integrative Relational Approach",
                )
                custom_modality_guidelines = st.text_area(
                    "Therapeutic Stance, Micro-Skills & What to Avoid",
                    value="Prioritize relational safety, emotional attunement, and collaborative exploration. Avoid unsolicited advice or rigid checklists.",
                    height=120,
                )
        else:
            selected_modality = chosen_mod

    if "Mode 2" in mode:
        persona_options = list(CLIENT_PERSONAS.keys()) + ["➕ Custom Client Persona"]
        selected_persona_key = st.selectbox("Select Client Persona:", persona_options)

        if selected_persona_key == "➕ Custom Client Persona":
            with st.expander("Build Custom Persona", expanded=True):
                c_name = st.text_input("Client Name", value="Alex")
                c_age = st.text_input("Age", value="31")
                c_concern = st.text_area(
                    "Presenting Concern",
                    value="Feeling stuck in a major life decision and struggling with sleep.",
                )
                c_core = st.text_area(
                    "Hidden Core Issue (revealed only with strong micro-skills)",
                    value="Fear of disappointing family expectations if they choose their own path.",
                )
                c_style = st.text_input(
                    "Communication Style",
                    value="Hesitant, thoughtful, slightly guarded at first.",
                )
                active_persona = {
                    "name": c_name,
                    "age": c_age,
                    "presenting_concern": c_concern,
                    "core_issue": c_core,
                    "affect_style": c_style,
                }
        else:
            active_persona = CLIENT_PERSONAS[selected_persona_key]
            with st.expander("View Client Intake Card", expanded=False):
                st.write(f"**Presenting Concern:** {active_persona['presenting_concern']}")
                st.write(f"**Affect / Style:** {active_persona['affect_style']}")

    st.divider()

    # Longitudinal Memory File Management
    st.subheader("📂 Longitudinal Client File")
    uploaded_file = st.file_uploader(
        "Upload Prior Client File (.json)",
        type=["json"],
        help="Upload a Case Formulation file saved from a previous session.",
    )
    if uploaded_file is not None:
        try:
            loaded_data = json.load(uploaded_file)
            st.session_state.case_formulation = loaded_data.get(
                "longitudinal_case_formulation", loaded_data
            )
            st.success("Prior Case Formulation loaded!")
        except Exception as e:
            st.error(f"Could not read JSON file: {e}")

    if st.session_state.case_formulation:
        with st.expander("Inspect Loaded Case Formulation"):
            st.json(st.session_state.case_formulation)

    st.divider()

    if st.button("🗑️ Clear Current Transcript", use_container_width=True):
        st.session_state.messages = []
        st.session_state.supervisor_report = None
        st.rerun()

    st.divider()

    # Hidden Instructor Controls (Auto-routes Ollama Cloud first -> OpenRouter ZDR failover)
    available_models = get_prioritized_models(max_output_price_per_m=0.50)
    model_choice = available_models[0]
    fallback_pool = available_models

    with st.expander("🔒 Instructor Controls", expanded=False):
        entered_pin = st.text_input("Instructor PIN", type="password")
        if entered_pin == instructor_pin:
            st.caption(f"Auto-Primary Default: `{model_choice}`")
            model_choice = st.selectbox(
                "Override Active Model (Ollama Cloud + OpenRouter ZDR):",
                available_models,
                index=0,
            )
            fallback_pool = [model_choice]
        elif entered_pin:
            st.error("Incorrect PIN")


# 9. Main Workspace Area
st.title("🧠 Counselling Training Lab")

# --- MODE 1 & MODE 2: LIVE PRACTICE CHAT ---
if "Mode 1" in mode or "Mode 2" in mode:
    if "Mode 1" in mode:
        st.subheader(f"Mode 1: Modality Modeling — {selected_modality}")
        st.caption(
            "Bring a simulated or personal issue. Observe how the AI demonstrates authentic micro-skills without generic advice-giving."
        )
        system_prompt = build_mode1_prompt(
            selected_modality,
            json.dumps(st.session_state.case_formulation)
            if st.session_state.case_formulation
            else "",
            custom_guidelines=custom_modality_guidelines,
        )
        chat_placeholder = "Share what's on your mind as the client..."
    else:
        p_name = active_persona.get("name", "Client")
        st.subheader(f"Mode 2: Deliberate Practice — Counselling {p_name}")
        st.caption(
            "You are the counsellor. Use reflections, open questions, and empathy to build safety and deepen disclosure."
        )
        system_prompt = build_mode2_prompt(
            active_persona,
            json.dumps(st.session_state.case_formulation)
            if st.session_state.case_formulation
            else "",
        )
        chat_placeholder = f"Respond as the counsellor to {p_name}..."

    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg["role"] == "assistant" and msg.get("model_used"):
                st.caption(f"Model: {msg['model_used']}")

    if user_input := st.chat_input(chat_placeholder):
        st.session_state.messages.append({"role": "user", "content": user_input})
        with st.chat_message("user"):
            st.markdown(user_input)

        api_messages = [{"role": "system", "content": system_prompt}] + [
            {"role": m["role"], "content": m["content"]}
            for m in st.session_state.messages
        ]

        with st.chat_message("assistant"):
            with st.spinner("Thinking..."):
                try:
                    reply, used_id = call_llm(
                        api_messages,
                        model_choice,
                        model_pool=fallback_pool,
                        json_mode=False,
                    )
                    display_model = used_id.split("/", 1)[0] + ": " + used_id.split("/")[-1]
                    st.markdown(reply)
                    st.caption(f"Model: {display_model}")
                    st.session_state.messages.append({
                        "role": "assistant",
                        "content": reply,
                        "model_used": display_model,
                    })
                except Exception as e:
                    st.error(f"Provider Error: {e}")

# --- MODE 3: AUTOMATED CLINICAL SUPERVISOR ---
elif "Mode 3" in mode:
    st.subheader(f"Mode 3: Clinical Supervisor & Case Formulation ({selected_modality})")

    if len(st.session_state.messages) < 2:
        st.info("Complete at least one exchange in Mode 1 or Mode 2 first.")
    else:
        st.write(f"**Current Transcript Length:** {len(st.session_state.messages)} messages")

        if st.button("📋 Generate Supervision Report & Case Formulation", type="primary"):
            formatted_lines = []
            for idx, m in enumerate(st.session_state.messages, 1):
                speaker = "STUDENT" if m["role"] == "user" else "AI_PARTNER"
                formatted_lines.append(f"Turn {idx} [{speaker}]: {m['content']}")
            transcript_text = "\n".join(formatted_lines)

            sup_system = build_mode3_prompt(
                selected_modality,
                json.dumps(st.session_state.case_formulation)
                if st.session_state.case_formulation
                else "",
                custom_guidelines=custom_modality_guidelines,
            )

            with st.spinner("Analyzing micro-skills and generating Case Formulation..."):
                try:
                    raw_json, _ = call_llm(
                        [
                            {"role": "system", "content": sup_system},
                            {"role": "user", "content": f"Evaluate this transcript:\n\n{transcript_text}"},
                        ],
                        model_choice,
                        model_pool=fallback_pool,
                        json_mode=True,
                    )
                    parsed = json.loads(raw_json)
                    st.session_state.supervisor_report = parsed
                    if "longitudinal_case_formulation" in parsed:
                        st.session_state.case_formulation = parsed["longitudinal_case_formulation"]
                except Exception as e:
                    st.error(f"Supervision Generation Error: {e}")

        if st.session_state.supervisor_report:
            report = st.session_state.supervisor_report
            eval_sum = report.get("evaluation_summary", {})
            counts = report.get("micro_skill_counts", {})

            st.divider()
            st.subheader("1. Clinical Evaluation Summary")
            col1, col2 = st.columns(2)
            col1.metric("Therapeutic Alliance Rating", f"{eval_sum.get('overall_alliance_rating', 'N/A')} / 5")
            col2.metric("Modality Adherence Rating", f"{eval_sum.get('modality_adherence_rating', 'N/A')} / 5")

            st.success(f"**Strengths:** {eval_sum.get('strengths_narrative', '')}")
            st.info(f"**Growth Edge:** {eval_sum.get('growth_edge_narrative', '')}")

            st.subheader("2. Micro-Skill Frequency Counts")
            c1, c2, c3 = st.columns(3)
            c1.metric("Open Questions", counts.get("open_questions", 0))
            c1.metric("Closed Questions", counts.get("closed_questions", 0))
            c2.metric("Simple Reflections", counts.get("simple_reflections", 0))
            c2.metric("Complex Reflections", counts.get("complex_reflections_feeling_meaning", 0))
            c3.metric("Affirmations / Validations", counts.get("affirmations_validations", 0))
            c3.metric("Unsolicited Advice / Fixing", counts.get("unsolicited_advice_or_fixing", 0))

            st.subheader("3. Turn-by-Turn Verbatim Feedback & Rewrites")
            for item in report.get("turn_by_turn_feedback", []):
                with st.expander(
                    f"Turn {item.get('turn_number', '')}: {item.get('skill_identified', 'Feedback')}",
                    expanded=True,
                ):
                    st.markdown(f"**Your Verbatim Response:** *\"{item.get('student_verbatim', '')}\"*")
                    st.markdown(f"**Clinical Impact:** {item.get('clinical_impact', '')}")
                    st.markdown(f"**Suggested Rewrite:** `{item.get('suggested_rewrite', '')}`")

            st.subheader("4. Longitudinal Case Formulation (For Next Session)")
            formulation = report.get("longitudinal_case_formulation", {})
            st.json(formulation)

            export_payload = {
                "exported_at": datetime.now().isoformat(),
                "modality_practiced": selected_modality,
                "longitudinal_case_formulation": formulation,
                "supervisor_summary": eval_sum,
            }
            st.download_button(
                label="💾 Download Client File (.json) for Next Session",
                data=json.dumps(export_payload, indent=2),
                file_name=f"client_session_file_{datetime.now().strftime('%Y%m%d_%H%M')}.json",
                mime="application/json",
                type="primary",
            )
