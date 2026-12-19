import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.audit.log import append_audit

I = TypeVar("I", bound=BaseModel)
O = TypeVar("O", bound=BaseModel)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolError(StrictModel):
    code: str
    retryable: bool
    detail: str


class ToolMeta(StrictModel):
    tool: str
    version: str
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    as_of: datetime


class ToolResult[O: BaseModel](StrictModel):
    ok: bool
    data: O | None = None
    error: ToolError | None = None
    meta: ToolMeta


@dataclass(frozen=True)
class ToolContext:
    request_id: str
    actor: str
    now: datetime
    session: Session


class Tool(Protocol[I, O]):
    name: str
    version: str
    side_effect: str
    input_model: type[I]
    output_model: type[O]

    def run(self, context: ToolContext, data: I) -> ToolResult[O]: ...


def canonical_json(value: object) -> str:
    def reject_floats(item: object) -> None:
        if isinstance(item, float):
            raise TypeError("tool inputs and outputs cannot contain floating-point values")
        if isinstance(item, dict):
            for nested in item.values():
                reject_floats(nested)
        elif isinstance(item, (list, tuple)):
            for nested in item:
                reject_floats(nested)

    reject_floats(value)
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool[Any, Any]] = {}

    def register(self, tool: Tool[Any, Any]) -> None:
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        if tool.side_effect not in {"read", "write"}:
            raise ValueError(f"invalid side-effect class for {tool.name}")
        self._tools[tool.name] = tool

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._tools))

    def invoke(
        self,
        name: str,
        context: ToolContext,
        payload: I | dict[str, object],
    ) -> ToolResult[BaseModel]:
        try:
            tool = self._tools[name]
        except KeyError as exc:
            raise LookupError(f"tool is not registered: {name}") from exc
        data = tool.input_model.model_validate(payload)
        input_json = canonical_json(data.model_dump(mode="json"))
        input_hash = hashlib.sha256(input_json.encode("utf-8")).hexdigest()
        previous = context.session.execute(
            text("""SELECT output_json,ok,error_code FROM tool_invocations
              WHERE request_id=:request_id AND tool_name=:name AND tool_version=:version
              AND input_hash=:input_hash AND ok=1 ORDER BY id DESC LIMIT 1"""),
            {"request_id": context.request_id, "name": tool.name,
             "version": tool.version, "input_hash": input_hash},
        ).mappings().first()
        if previous is None:
            result = tool.run(context, data)
            result = result.model_copy(update={
                "meta": ToolMeta(
                    tool=tool.name,
                    version=tool.version,
                    input_hash=input_hash,
                    as_of=context.now,
                )
            })
            output_json = canonical_json(result.model_dump(mode="json"))
            replayed = False
        else:
            cached = json.loads(previous["output_json"])
            cached_data = cached.get("data")
            if not isinstance(cached_data, dict):
                raise ValueError(f"successful cached tool result has no data: {name}")
            cached["data"] = tool.output_model.model_validate(cached_data)
            result = ToolResult[BaseModel].model_validate(cached)
            result = result.model_copy(update={
                "meta": ToolMeta(
                    tool=tool.name,
                    version=tool.version,
                    input_hash=input_hash,
                    as_of=context.now,
                )
            })
            output_json = str(previous["output_json"])
            replayed = True
        audit_hash = append_audit(
            context.session,
            context.request_id,
            "TOOL_CALL",
            None,
            None,
            "tool",
            tool.name,
            {
                "input_hash": input_hash,
                "ok": result.ok,
                "error_code": result.error.code if result.error else None,
                "replayed": replayed,
            },
            context.now.isoformat(),
        )
        audit_seq = context.session.execute(
            text("SELECT seq FROM audit_events WHERE entry_hash=:hash"),
            {"hash": audit_hash},
        ).scalar_one()
        context.session.execute(
            text("""INSERT INTO tool_invocations
              (request_id,tool_name,tool_version,input_json,input_hash,output_json,
               ok,error_code,audit_seq,created_at)
              VALUES (:request_id,:name,:version,:input_json,:input_hash,:output_json,
               :ok,:error_code,:audit_seq,:created_at)"""),
            {
                "request_id": context.request_id,
                "name": tool.name,
                "version": tool.version,
                "input_json": input_json,
                "input_hash": input_hash,
                "output_json": output_json,
                "ok": int(result.ok),
                "error_code": result.error.code if result.error else None,
                "audit_seq": audit_seq,
                "created_at": context.now.isoformat(),
            },
        )
        return result
