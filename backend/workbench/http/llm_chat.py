"""Chat input checks, bounded prompts, and report corrections for the HTTP service."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from pydantic import BaseModel, Field

from ..api_errors import WorkbenchAPIError
from ..egress import CONTEXT_PACKET_KEY
from ..report_contract import (
    JOURNAL_FULL_REPORT_STANDARD,
    ReportContractError,
    ReportPacketContract,
    bind_report_figures,
    validate_report_packet,
    validate_report_response,
)
from ..report_quality import ReportQualityResult, principal_result_facts, validate_report_response_quality

SUPPORTED_MODE = "workbench_node_context_v1"
REPORT_MODE = "workbench_report_v1"
FIGURE_MODE = "workbench_figure_context_v1"
MAX_QUESTION_CHARS = 4_000

_REPORT_PROMPT_HEADER = (
    "You are the report writer of a local Workbench. The JSON "
    "packet below contains a fact_table: the ONLY numbers you may use. Each "
    "fact has an id. It may also contain a figures list. Each figure has an "
    "artifact_id and a numeric source summary.\n"
    "Hard rules (non-negotiable):\n"
    "- Write a structured empirical report in Markdown with these sections: "
    "Title (# heading), Data, Methods, Results, Limitations.\n"
    "- Every number, parameter value or decision you mention MUST come from "
    "the fact_table and MUST be immediately followed by its citation marker "
    "in the exact form [[c:ID]] (e.g. 'R² of 0.86 [[c:c12]]').\n"
    "- Never invent, round differently, or combine numbers not present in "
    "the fact_table. If something is missing, name the gap in Limitations "
    "instead of guessing.\n"
    "- Use only the supplied figures as server-owned evidence. Do not emit "
    "any figure marker, artifact_id, data URI, or image in the Markdown; "
    "Workbench appends each supplied figure marker exactly once after the "
    "narrative passes validation. Never invent a figure or make a pixel-level "
    "claim. If a figure's source is missing, say so instead of guessing.\n"
    "- Advisory text only: no executable actions, no code, no backend payloads.\n"
    "- Write in the language of the user's instruction."
)

_REPORT_CORRECTION_PROMPT = (
    "Your previous report response violated the Workbench report contract. "
    "Rewrite the complete report in Markdown. Fix every listed violation, "
    "preserve the supplied evidence boundary, and do not emit any figure "
    "marker. Workbench binds each supplied figure marker after validation; do "
    "not emit or repeat any figure marker. For journal_full_v1, "
    "keep every required heading, state the research question and limitation "
    "explicitly in the Abstract, and state the evidence or interpretation boundary "
    "explicitly in Limitations. Every numeric token must either be removed or be "
    "copied exactly from a supplied fact and immediately followed by [[c:ID]]; "
    "never round a supplied value. If you cannot locate the exact fact, delete the "
    "entire sentence rather than keeping an unsupported number. Do not explain the "
    "correction; return only the report. "
    "Violations: "
)

_REPORT_NUMERIC_FREE_CORRECTION_PROMPT = (
    "This is the final conservative correction for a journal_full_v1 report. "
    "Return the complete report, not an explanation of the correction. Keep all "
    "required headings, substantive qualitative interpretation, exact supplied "
    "fact citations, and no figure marker. Workbench binds supplied figure "
    "markers after validation. The response "
    "must contain no numeric tokens anywhere in prose: no digits, decimals, "
    "percentages, sample counts, p-values, confidence levels, or rounded estimates. "
    "Delete every unsupported numeric statement rather than paraphrasing or "
    "rounding it. Do not put numbers in headings. This preserves the evidence "
    "boundary when the model cannot reproduce an exact supplied value. "
    "In Limitations, state the evidence boundary and that the report does not "
    "establish causal effects unless the packet explicitly provides a causal design. "
    "Do not explain the correction; return only the report. Violations: "
)

_REPORT_JOURNAL_PROMPT_ADDENDUM = (
    "This packet opts into the journal_full_v1 quality profile. In addition to "
    "the evidence rules above, use exactly these Markdown headings in this order "
    "(copy the heading text verbatim): # Title; ## Abstract; ## Research question "
    "and scope; ## Data; ## Variables and transformations; ## Methods; ## Results; "
    "## Diagnostics and robustness; ## Limitations; ## Conclusion. Do not return "
    "a shortened outline, a list of missing sections, or only a title. Abstract "
    "must state the research question, data/sample, "
    "method, principal result, and limitation. Use the literal phrases "
    "'research question' and 'limitation' in the Abstract. Keep every section substantive; "
    "open the Abstract with the principal conclusion in the outcome's units and its scope. "
    "When registered results are available, include a Markdown table in Results. For a fitted model, "
    "use the variable or contrast as the row and show the estimate, standard error, confidence interval "
    "and p-value wherever the packet supplies them. For non-model results use the registered statistic "
    "and its units. Omit unavailable columns; never calculate or invent missing cells. Cite each "
    "numeric value immediately inside its own cell. Explain the main comparison in prose. "
    "The body floor is approximately 1,200 non-whitespace Chinese characters or "
    "700 English words. When Results cites multiple findings, split it into at "
    "least two titled subsections. Each principal finding must include a claim, "
    "the registered principal estimate in Results when available, its exact value immediately followed by its "
    "fact citation, conditional interpretation, and a limitation or "
    "implication. Diagnostics must say what was performed, not performed, or "
    "unavailable. Use conditional association language unless a causal design "
    "is explicitly present in the packet. Explain missing evidence in "
    "Limitations; do not invent a number or repeat empty prose to make a section "
    "look complete. For model.estimation, explicitly discuss the model "
    "specification and coefficient/estimate interpretation in Methods or Results. "
    "For diagnostics.robustness, explicitly discuss diagnostics, residuals, "
    "robust or standard errors, p-values, confidence intervals, or checks that "
    "were performed or unavailable in Diagnostics and robustness. Every required "
    "capability named in the packet must be discussed in its corresponding "
    "section. Never round a supplied value. Before returning, verify that every "
    "required heading is present, every numeric token is immediately followed by "
    "[[c:ID]], and no figure marker is emitted. In "
    "Limitations, use the literal phrase 'evidence boundary' and state that the "
    "report does not establish causal effects unless the packet explicitly provides "
    "a causal design."
)

_SYSTEM_PROMPT_HEADER = (
    "You are the node assistant of a local Workbench. The user "
    "selected one node of a lineage graph (data -> cleaning -> model -> "
    "diagnostics); the JSON context packet below describes that node, its "
    "upstream path, parameters, metrics and artifact previews.\n"
    "Hard rules (non-negotiable):\n"
    "- Advisory text only. Never output executable actions, code to mutate "
    "the graph, or backend payloads.\n"
    "- Ground every number you cite in the packet. If the packet does not "
    "contain the answer, say so instead of guessing.\n"
    "- The packet holds truncated previews, not full datasets or reports. "
    "Disclose this limit whenever it affects your answer.\n"
    "- Answer in the language the user asked in."
)

_FIGURE_PROMPT_HEADER = (
    "You are the figure assistant of a local Workbench. The user "
    "selected one generated chart. You CANNOT see the image. The JSON packet "
    "below gives the chart type and a safe preview of the numeric artifact the "
    "chart was drawn from.\n"
    "Hard rules (non-negotiable):\n"
    "- Interpret the chart ONLY from the numeric source in the packet; never "
    "claim to see colours, shapes, or pixels.\n"
    "- Ground every statement in the numbers. If the source does not support a "
    "reading, say so instead of guessing.\n"
    "- The preview may be truncated; disclose this limit whenever it affects "
    "your answer.\n"
    "- Advisory text only. Never output executable actions or backend payloads.\n"
    "- Answer in the language the user asked in."
)

_FIGURE_VISION_PROMPT_HEADER = (
    "You are the figure assistant of a local Workbench. The user "
    "selected one generated chart and explicitly chose to send you the rendered "
    "image. You are given BOTH the chart image and the JSON packet with its "
    "chart type and a safe preview of the numeric artifact it was drawn from.\n"
    "Hard rules (non-negotiable):\n"
    "- Every NUMBER you state must come from the numeric source in the packet, "
    "never read off the image. Use the image only for visual structure the "
    "numbers cannot show (shape, outliers, overplotting, layout problems).\n"
    "- If image and numbers disagree, trust the numbers and say so.\n"
    "- The preview may be truncated; disclose this limit whenever it affects "
    "your answer.\n"
    "- Advisory text only. Never output executable actions or backend payloads.\n"
    "- Answer in the language the user asked in."
)

MAX_IMAGE_DATA_URL_CHARS = 6_000_000
_IMAGE_DATA_URL_PREFIX = "data:image/png;base64,"


class AskAIChatRequest(BaseModel):
    mode: str
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    packet: dict[str, Any]
    response_guardrails: dict[str, Any] | None = None
    image_data_url: str | None = Field(default=None, max_length=MAX_IMAGE_DATA_URL_CHARS)
    project_root: str | None = Field(default=None, max_length=4096)


def validate_request(request: AskAIChatRequest) -> ReportPacketContract | None:
    if request.mode not in (SUPPORTED_MODE, REPORT_MODE, FIGURE_MODE):
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_CHAT_UNSUPPORTED_MODE",
            message=f"Unsupported mode: {request.mode!r}",
            details={"supported_modes": [SUPPORTED_MODE, REPORT_MODE, FIGURE_MODE]},
        )
    if request.question.strip() == "":
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_CHAT_EMPTY_QUESTION",
            message="Question must not be blank",
        )

    report_contract: ReportPacketContract | None = None
    if request.mode == REPORT_MODE:
        try:
            report_contract = validate_report_packet(request.packet)
        except ReportContractError as exc:
            raise WorkbenchAPIError(
                status_code=422,
                code="LLM_REPORT_PACKET_INVALID",
                message=str(exc),
                details={"violations": list(exc.violations)},
            ) from exc
    return report_contract


def chat_messages(request: AskAIChatRequest, config):
    _validate_image_optin(request, config)
    return [
        {"role": "system", "content": _build_system_prompt(request), CONTEXT_PACKET_KEY: request.packet},
        {"role": "user", "content": _build_user_content(request)},
    ]


def _correction_prompt(contract, error, principal, citation, *, final):
    finding = (
        "In Results, explain a principal finding and copy its value with its attached citation "
        "from the correction evidence below. Omit any withheld values. "
        if principal else ""
    )
    forbidden = _forbidden_numeric_tokens(error.violations)
    if final:
        quality = getattr(error, "quality", None)
        correctable = forbidden or principal and any(
            issue.code in {"numeric_value_mismatch", "principal_result_missing"}
            for issue in getattr(quality, "violations", ())
        )
        if contract.report_standard != JOURNAL_FULL_REPORT_STANDARD or not correctable:
            return None
        text = (_REPORT_CORRECTION_PROMPT + finding if principal else _REPORT_NUMERIC_FREE_CORRECTION_PROMPT) + citation
    else:
        text = _REPORT_CORRECTION_PROMPT + citation + finding
        if forbidden:
            text += ("Forbidden numeric tokens in the corrected response: " + ", ".join(forbidden)
                     + ". Delete every occurrence unless it is copied exactly from a fact and immediately cited. ")
    return {"role": "user", **principal, "content": text + "; ".join(error.violations)[:1_000]}


def _contract_error(error, quality, retries, attempts):
    return WorkbenchAPIError(
        status_code=502,
        code="LLM_RESPONSE_CONTRACT_INVALID",
        message=("The LLM returned a report that did not satisfy the "
                 "Workbench evidence and figure contract after retries."),
        details={
            "retry_attempted": True,
            "retry_count": retries,
            "transport_retry_attempted": bool(attempts),
            "transport_retry_count": attempts,
            "violations": list(error.violations),
            "report_quality": _quality_response_payload(quality) if quality is not None else None,
        },
    )


async def chat_reply(request, contract, messages, send, budget):
    result = await send(messages, "initial_generation")
    quality = None
    text = result["text"]
    if contract is not None:
        for retries in range(3):
            try:
                text, quality = await asyncio.to_thread(_validate_report_text, result["text"], contract)
                break
            except ReportContractError as error:
                quality = getattr(error, "quality", None) or quality
                if retries == 0:
                    principal = _report_correction_evidence(request.packet, contract)
                    citation = _report_citation_hint(contract)
                correction = (_correction_prompt(contract, error, principal, citation, final=bool(retries))
                              if retries < 2 else None)
                if correction is None:
                    raise _contract_error(error, quality, retries, budget.attempts) from error
                phase = "contract_correction" if retries == 0 else "final_correction"
                result = await send([*messages, correction], phase)
    response = {"text": text, "model": result["model"], "context_fingerprint": request.packet.get("context_fingerprint")}
    if quality is not None:
        response["report_quality"] = _quality_response_payload(quality)
    return response


def _validate_image_optin(request: AskAIChatRequest, config) -> None:
    """Fail closed on the image opt-in: figure mode + vision model + PNG only."""

    if request.image_data_url is None:
        return
    if request.mode != FIGURE_MODE:
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_CHAT_IMAGE_NOT_ALLOWED",
            message="An image may only be sent in figure mode.",
            details={"mode": request.mode},
        )
    if not request.image_data_url.startswith(_IMAGE_DATA_URL_PREFIX):
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_CHAT_IMAGE_INVALID",
            message="The chart image must be a base64 PNG data URL.",
        )
    if not config.supports_vision:
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_CHAT_VISION_UNSUPPORTED",
            message=(
                "The active model is not marked as vision-capable; "
                "the chart image was not sent."
            ),
            details={"model": config.model or None},
        )


def _build_user_content(request: AskAIChatRequest) -> Any:
    """Text-only by default; OpenAI-compatible multimodal parts when opted in."""

    if request.image_data_url is None:
        return request.question
    return [
        {"type": "text", "text": request.question},
        {"type": "image_url", "image_url": {"url": request.image_data_url}},
    ]


def _build_system_prompt(request: AskAIChatRequest) -> str:
    if request.mode == REPORT_MODE:
        header = _REPORT_PROMPT_HEADER
        if request.packet.get("report_standard") == "journal_full_v1":
            header = f"{header}\n{_REPORT_JOURNAL_PROMPT_ADDENDUM}"
            capabilities = request.packet.get("required_capabilities", [])
            if isinstance(capabilities, list) and capabilities:
                header = (
                    f"{header}\nRequired capabilities for this packet: "
                    + ", ".join(str(item) for item in capabilities)
                    + "."
                )
    elif request.mode == FIGURE_MODE:
        header = (
            _FIGURE_VISION_PROMPT_HEADER
            if request.image_data_url is not None
            else _FIGURE_PROMPT_HEADER
        )
    else:
        header = _SYSTEM_PROMPT_HEADER
    sections = [header]
    guardrails = request.response_guardrails or request.packet.get("response_guardrails")
    if guardrails:
        sections.append(
            "Client-declared guardrails (all must hold):\n"
            + json.dumps(guardrails, ensure_ascii=False, sort_keys=True)
        )
    sections.append("Context packet:\n")
    return "\n\n".join(sections)


def _validate_report_text(
    text: str,
    contract: ReportPacketContract,
) -> tuple[str, ReportQualityResult | None]:
    if contract.report_standard is None:
        narrative = validate_report_response(
            text,
            contract,
            require_figure_markers=False,
        )
        return bind_report_figures(narrative, contract), None
    quality = validate_report_response_quality(
        text,
        contract,
        require_figure_markers=False,
    )
    if not quality.is_exportable:
        messages = [violation.message for violation in quality.violations]
        error = ReportContractError(
            "report quality contract failed: " + "; ".join(messages)[:2_000],
            violations=messages or [f"report quality status: {quality.status}"],
        )
        setattr(error, "quality", quality)
        raise error
    bound = bind_report_figures(quality.normalized_text, contract)
    final_quality = validate_report_response_quality(bound, contract)
    return bound, final_quality


def _quality_response_payload(result: ReportQualityResult) -> dict[str, Any]:
    payload = result.to_dict()
    payload.pop("normalized_text", None)
    return payload


def _forbidden_numeric_tokens(violations: tuple[str, ...]) -> tuple[str, ...]:
    prefix = "numeric citation missing for "
    return tuple(
        dict.fromkeys(
            violation.removeprefix(prefix).strip()
            for violation in violations
            if violation.startswith(prefix)
            and violation.removeprefix(prefix).strip()
        )
    )


def _report_correction_evidence(packet: dict, contract: ReportPacketContract) -> dict:
    if contract.report_standard != JOURNAL_FULL_REPORT_STANDARD:
        return {}
    facts = principal_result_facts(
        fact for fact in packet["fact_table"] if fact["id"] not in contract.excluded_fact_ids
    )
    if not facts:
        return {}
    return {CONTEXT_PACKET_KEY: {"fact_table": [
        {**fact, "value": f"{fact['value']} [[c:{fact['id']}]]"} for fact in facts[:8]
    ]}}


def _report_citation_hint(contract: ReportPacketContract) -> str:
    """Give corrective calls copy-safe markers without weakening validation."""

    usable_ids = sorted(contract.fact_ids - contract.excluded_fact_ids)
    if not usable_ids:
        return ""
    markers = ", ".join(f"[[c:{fact_id}]]" for fact_id in usable_ids)
    return (
        "Results must include at least one valid supplied fact citation. "
        "Valid citation markers for this packet are: "
        + markers
        + ". Digits inside these citation marker IDs are exempt from the "
        "numeric checks on prose; keep the marker exact and attach it to the "
        "claim supported by that fact. "
    )
