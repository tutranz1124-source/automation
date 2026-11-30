import json
import pytest

from automation.providers import StructuredJSONCodec, response_schema, prepare_request, load_bundle
from test_orchestrator import controller, response
from test_workspace import fixture_repo


def packet(envelope, patch):
    return json.dumps({"envelope": envelope.model_dump(mode="json"),
                       "patch": None if patch is None else patch.decode("utf-8")}).encode()


def test_codec_preserves_patch(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    envelope, patch = response(state, "original", "candidate")
    result = StructuredJSONCodec().decode(packet(envelope, patch), 10000)
    assert result.envelope == envelope and result.patch == patch
    with pytest.raises(ValueError):
        StructuredJSONCodec().decode(packet(envelope, patch), 1)
    with pytest.raises(ValueError):
        StructuredJSONCodec().decode(packet(envelope, None), 10000)


def test_no_patch_done(controller):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True)
    envelope, patch = response(state, decision="DONE")
    assert StructuredJSONCodec().decode(packet(envelope, patch), 10000).patch is None


def test_schema_and_extra_fields():
    schema = response_schema()
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"envelope", "patch"}
    assert schema["properties"]["envelope"]["additionalProperties"] is False
    with pytest.raises(ValueError):
        StructuredJSONCodec().decode(b'{"command":"run"}', 10000)


def test_request_and_stale_bundle(controller, tmp_path):
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True, task_text="Improve source")
    request = prepare_request(engine, state.session_id, ["src/a.txt"])
    assert request.base_commit == state.last_accepted_commit
    assert request.iteration == 1 and len(request.prompt_digest) == 64
    assert "Improve source" in request.prompt and "original" in request.prompt
    envelope, patch = response(state, "original", "candidate")
    path = tmp_path / "bundle.json"
    path.write_bytes(packet(envelope.model_copy(update={"iteration": 2}), patch))
    with pytest.raises(ValueError):
        load_bundle(engine, state.session_id, path)
    path.write_bytes(packet(envelope, patch))
    assert load_bundle(engine, state.session_id, path).patch == patch


def test_duplicate_bundle_metadata_rejected():
    raw = (b'{"envelope":{"schema_version":1,"session_id":"s","task_id":"t",'
           b'"iteration":1,"iteration":2,"base_commit":"' + b'a'*40 +
           b'","decision":"DONE","summary":"done","artifact_type":"none",'
           b'"artifact_reference":null,"expected_files":[]},"patch":null}')
    with pytest.raises(ValueError):
        StructuredJSONCodec().decode(raw, 10000)


def test_structured_prompt_compact_context(controller):
    from automation.manual_bridge import prepare_prompt
    _, engine, profile = controller
    state = engine.start(profile, confirmed=True, task_text="Improve source")
    manual = json.loads(prepare_prompt(engine, state.session_id, ["src/a.txt"]).split("\n\n", 1)[1])
    request = prepare_request(engine, state.session_id, ["src/a.txt"])
    context_text = request.prompt.split("\n\n", 1)[1]
    structured = json.loads(context_text)
    assert "response_template" not in structured
    assert structured == {k: v for k, v in manual.items() if k != "response_template"}
    assert len(context_text) < len(json.dumps(manual, ensure_ascii=True, indent=2))
