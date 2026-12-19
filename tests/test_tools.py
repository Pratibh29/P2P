from datetime import UTC, datetime

from pydantic import Field
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from p2p.audit.verify import verify_audit
from p2p.db.schema import init_db
from p2p.tools.base import (
    StrictModel,
    ToolContext,
    ToolMeta,
    ToolRegistry,
    ToolResult,
)


class EchoInput(StrictModel):
    value: int = Field(strict=True)


class EchoOutput(StrictModel):
    value: int


class EchoTool:
    name = "test.echo"
    version = "1"
    side_effect = "read"
    input_model = EchoInput
    output_model = EchoOutput

    def __init__(self) -> None:
        self.calls = 0

    def run(self, context: ToolContext, data: EchoInput) -> ToolResult[EchoOutput]:
        self.calls += 1
        return ToolResult(
            ok=True,
            data=EchoOutput(value=data.value),
            meta=ToolMeta(
                tool=self.name,
                version=self.version,
                input_hash="0" * 64,
                as_of=context.now,
            ),
        )


def test_registry_audits_invocations_and_replays_success_by_input_hash() -> None:
    engine = create_engine("sqlite:///:memory:")
    init_db(engine)
    tool = EchoTool()
    registry = ToolRegistry()
    registry.register(tool)
    with Session(engine) as session:
        context = ToolContext(
            request_id="request-1",
            actor="test",
            now=datetime(2026, 12, 19, tzinfo=UTC),
            session=session,
        )
        first = registry.invoke("test.echo", context, {"value": 7})
        second = registry.invoke("test.echo", context, {"value": 7})
        assert first.ok and first.data.value == 7
        assert second.ok and second.data.value == 7
        assert first.meta.input_hash == second.meta.input_hash
        assert tool.calls == 1
        assert session.execute(
            text("SELECT COUNT(*) FROM tool_invocations WHERE request_id='request-1'")
        ).scalar_one() == 2
        assert verify_audit(session, "request-1")
    engine.dispose()


def test_registry_rejects_duplicate_names_and_float_inputs() -> None:
    registry = ToolRegistry()
    registry.register(EchoTool())
    try:
        registry.register(EchoTool())
    except ValueError as exc:
        assert "already registered" in str(exc)
    else:
        raise AssertionError("duplicate tool registration should fail")

    try:
        from p2p.tools.base import canonical_json

        canonical_json({"amount": 1.5})
    except TypeError as exc:
        assert "floating-point" in str(exc)
    else:
        raise AssertionError("tool JSON must reject floating-point values")
