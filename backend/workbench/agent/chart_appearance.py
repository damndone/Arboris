"""Presentation revisions anchored to an immutable show_chart result."""
import json
import re
from typing import Literal, NotRequired

from pydantic import BaseModel, ConfigDict, Field, model_validator, with_config
from typing_extensions import TypedDict

from ..api_errors import WorkbenchAPIError
from ..canonical import sha256_canonical
from .session import EntryRef, SessionAppendConflict, SessionAppendPendingError


@with_config(ConfigDict(extra="forbid"))
class ChartAppearance(TypedDict):
    palette: NotRequired[Literal["default", "colorblind", "monochrome"]]
    size: NotRequired[Literal["compact", "standard", "large"]]


class AppearanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: str = Field(min_length=1, max_length=128)
    appearance: ChartAppearance | None = None
    instruction: str | None = Field(default=None, min_length=1, max_length=150)

    @model_validator(mode="after")
    def one_edit(self):
        if (self.model_fields_set - {"expected_revision"} not in ({"appearance"}, {"instruction"})
                or not (self.appearance or self.instruction)):
            raise ValueError("Specify one appearance change or one chart appearance instruction.")
        return self


class ChartRevision(TypedDict):
    chart_id: str
    chart_revision: str
    appearance: ChartAppearance


# Match the entire request so a second instruction cannot be hidden in a style request.
_INSTRUCTIONS = {
    "palette": {"colorblind": ("colorblind palette", "colorblind-friendly palette", "色盲友好配色"),
                "monochrome": ("monochrome palette", "单色配色", "monochrome", "单色"), "default": ("default palette", "默认配色")},
    "size": {"compact": ("compact size", "紧凑尺寸", "缩小这张图", "缩小图表", "make this chart smaller"), "standard": ("standard size", "标准尺寸"),
             "large": ("large size", "大尺寸", "放大这张图", "放大图表", "make this chart larger")},
}


def requested_appearance(body):
    if body.appearance:
        return body.appearance
    instruction = re.sub(r"^(?:please |请)?(?:use |set to |使用|改为|改成|设为)?", "",
                         body.instruction.strip().casefold()).rstrip("。.!！").strip()
    for field, options in _INSTRUCTIONS.items():
        for value, phrases in options.items():
            if instruction in phrases:
                return {field: value}
    raise WorkbenchAPIError(status_code=422, code="CHART_APPEARANCE_UNCLEAR",
                            message="Choose a chart palette or size, for example ‘use monochrome palette’ or ‘使用大尺寸’.")


def chart_envelope(message):
    if message.get("role") == "tool" and message.get("name") == "show_chart":
        try:
            envelope = json.loads(message["content"])
            output = envelope["output"]
            if envelope["ok"] is True and output["shown"] is True and output["chart"]["points"]:
                return envelope
        except (KeyError, TypeError, ValueError):
            pass
    return None


def revise(repository, session, leaf, chart_id, body):
    branch = repository.get_branch(session, leaf_entry_id=leaf, payload_entry_types=frozenset({"chart_appearance"}))
    if not any(e.session_id == session and e.entry_id == chart_id and e.entry_type == "message" for e in branch):
        raise WorkbenchAPIError(status_code=404, code="CHART_NOT_FOUND", message="Select a chart from this session.")
    envelope = chart_envelope(repository.get_entry(EntryRef(session, chart_id)).payload)
    if envelope is None:
        raise WorkbenchAPIError(status_code=404, code="CHART_NOT_FOUND", message="Select a successfully drawn chart.")
    digest = sha256_canonical(envelope["output"]["chart"])
    current = next((e for e in reversed(branch) if e.entry_type == "chart_appearance" and e.session_id == session
                    and e.payload.get("chart_id") == chart_id), None)
    patch = requested_appearance(body)
    prior = current.entry_id if current else chart_id
    style = current.payload["appearance"] if current else {}
    conflict = WorkbenchAPIError(status_code=409, code="CHART_REVISION_CHANGED",
                                 message="The chart revision changed. Reopen the selected chart.")
    if current and current.payload["source_sha256"] != digest:
        raise conflict
    if body.expected_revision != prior:
        if not current or current.payload["previous"] != body.expected_revision or current.payload["patch"] != patch:
            raise conflict
    else:
        updated = {**style, **patch}
        if updated != style:
            try:
                event = repository.append_once(session, "chart_appearance", {
                    "chart_id": chart_id, "source_sha256": digest, "previous": prior, "patch": patch, "appearance": updated,
                }, key=f"chart/{chart_id}/{prior}", stage="appearance", expected_leaf=leaf)
            except (SessionAppendConflict, SessionAppendPendingError) as exc:
                raise conflict from exc
            prior, style = event.entry_id, updated
    return {"chart_id": chart_id, "chart_revision": prior, "appearance": style}


def project_appearance(message, revision):
    envelope = chart_envelope(message)
    if envelope and sha256_canonical(envelope["output"]["chart"]) == revision.payload["source_sha256"]:
        envelope["output"]["chart"]["appearance"] = revision.payload["appearance"]
        envelope["output"]["chart_revision"] = revision.entry_id
        message["content"] = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
