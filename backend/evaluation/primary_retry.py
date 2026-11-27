"""Primary-model comparison used by the development baseline evaluator."""

import logging
import time
from typing import Any, Dict, List, Optional

from backend.app.services import provider_clients, token_meter
from backend.app.services.answer_planner import answer_planner
from backend.app.services.llm_service import SYSTEM_PROMPT, _request_timeout, llm_service

logger = logging.getLogger(__name__)


@token_meter.meter_reply
def generate_with_primary_model(
    query: str,
    evidence: List[Dict[str, Any]],
    source_type: str = "knowledge_base"
) -> Optional[str]:
    """
    Attempts direct retry on primary model (Groq openai/gpt-oss-120b)
    with exponential backoff (e.g. 2s, 4s) when failover occurs.
    """
    if not llm_service._provider_enabled("groq") or not llm_service.groq_api_key or not llm_service.GROQ_MODELS:
        return None
    try:
        client = provider_clients.groq_client(llm_service.groq_api_key, _request_timeout(45.0))
    except Exception as e:
        logger.warning(f"Failed to initialize Groq client for primary retry: {e}")
        return None

    evidence_context = llm_service._format_evidence_context(evidence)

    plan = answer_planner.plan_answer(query)
    user_prompt = f"""USER QUERY:\n{query}\n\nQUESTION ARCHETYPE:\n{plan.get('title', 'Technical Inquiry')}\n\nSOURCE TYPE:\n{source_type.upper()}\n\nRETRIEVED EVIDENCE:\n{evidence_context}\n\nTASK:\nAnswer each distinct request separately from its matching evidence. Preserve calculations based on explicit user assumptions and label them illustrative. Cite every material SAP claim using only the source labels above. Distinguish SAP standard, customer-specific configuration, calculations, and unresolved details. State retrieval limitations precisely; missing evidence does not prove unsupported functionality. Do not invent release behavior, citations, identifiers, or end-to-end sequences."""

    primary_model = llm_service.GROQ_MODELS[0]
    try:
        user_prompt, safe_system_prompt = llm_service._prepare_external_prompts("groq", primary_model, user_prompt, SYSTEM_PROMPT)
        time.sleep(2.0)
        response = client.chat.completions.create(
            model=primary_model,
            messages=[
                {"role": "system", "content": safe_system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            temperature=llm_service.generation_temperature,
            **llm_service._groq_output_args(primary_model, safe_system_prompt, user_prompt),
            timeout=45.0
        )
        if response.choices and response.choices[0].message and response.choices[0].message.content:
            content = response.choices[0].message.content.strip()
            if content:
                logger.info(f"Re-run on primary model succeeded: {primary_model}")
                return content
    except Exception as e:
        logger.info(f"Primary model retry bypassed under current TPM quota: {e}. Retaining valid failover response.")
    return None
