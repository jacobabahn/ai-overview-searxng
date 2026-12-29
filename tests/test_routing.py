from dataclasses import replace

import pytest

from ai_overview.config import Config, Profile
from ai_overview.errors import OverviewError
from ai_overview.routing import model_protocol, selected_profile
from ai_overview.state import initial_state


def profile() -> Profile:
    return Config.from_dict(
        {
            "default_profile": "go",
            "profiles": {"go": {"backend": "opencode_go", "model": "deepseek-v4.1-flash"}},
        }
    ).profiles["go"]


def test_selected_profile_changes_protocol_and_keeps_credentials() -> None:
    p = replace(profile(), api_key="secret", options={"reasoning_effort": "low"})
    state = replace(initial_state("q?", (), "go"), model="minimax-m3", protocol="anthropic")
    selected = selected_profile(p, state)
    assert selected.endpoint == "https://opencode.ai/zen/go/v1/messages"
    assert selected.protocol == "anthropic"
    assert selected.api_key == "secret"
    assert selected.options == {}
    assert "secret" not in repr(selected)


@pytest.mark.parametrize("model,protocol", [("glm-5.2", "chat"), ("minimax-m3", "anthropic")])
def test_thinking_control_is_scoped_to_configured_model(model: str, protocol: str) -> None:
    p = replace(profile(), options={"thinking": {"type": "disabled"}})
    initial = initial_state("q?", (), "go")
    assert selected_profile(p, initial).options == p.options
    pinned = replace(initial, model=p.model, protocol=p.protocol)
    assert selected_profile(p, pinned).options == p.options
    switched = replace(initial, model=model, protocol=protocol)
    assert selected_profile(p, switched).options == {}


@pytest.mark.parametrize(
    "protocol,suffix",
    [("chat", "chat/completions"), ("responses", "responses"), ("anthropic", "messages")],
)
def test_initial_and_selected_go_models_share_endpoint_rules(protocol: str, suffix: str) -> None:
    configured = Config.from_dict(
        {
            "default_profile": "go",
            "profiles": {
                "go": {"backend": "opencode_go", "model": "chosen", "protocol": protocol},
            },
        }
    ).profiles["go"]
    state = replace(initial_state("q?", (), "go"), model="chosen", protocol=protocol)
    selected = selected_profile(profile(), state)
    assert selected.endpoint == configured.endpoint == f"https://opencode.ai/zen/go/v1/{suffix}"
    custom = replace(profile(), endpoint="https://proxy.example/go/chat/completions")
    assert selected_profile(custom, state).endpoint == f"https://proxy.example/go/{suffix}"


def test_pinned_go_protocol_corrects_a_mismatched_standard_endpoint() -> None:
    p = replace(
        profile(), protocol="anthropic", endpoint="https://opencode.ai/zen/go/v1/chat/completions"
    )
    pinned = replace(initial_state("q?", (), "go"), model=p.model, protocol=p.protocol)
    assert selected_profile(p, pinned).endpoint == "https://opencode.ai/zen/go/v1/messages"


def test_custom_go_endpoint_requires_the_configured_protocol() -> None:
    p = replace(profile(), endpoint="https://proxy.example/custom")
    pinned = replace(initial_state("q?", (), "go"), model=p.model, protocol=p.protocol)
    assert selected_profile(p, pinned).endpoint == p.endpoint
    with pytest.raises(OverviewError, match="Configure a standard Go API endpoint") as error:
        selected_profile(p, replace(pinned, model="minimax-m3", protocol="anthropic"))
    assert error.value.code == "configuration"


def test_routing_prefers_operator_overrides_and_sends_unknown_models_to_messages() -> None:
    p = replace(profile(), model_protocols={"custom": "anthropic", "glm-5.2": "responses"})
    assert model_protocol(p, "custom") == "anthropic"
    assert model_protocol(p, "glm-5.2") == "responses"
    assert model_protocol(p, "unknown") == "anthropic"
    assert model_protocol(p, p.model) == p.protocol


def test_signed_selection_remains_pinned_when_default_changes() -> None:
    p = profile()
    state = replace(initial_state("q?", (), "go"), model=p.model, protocol=p.protocol)
    changed = replace(
        p,
        model="minimax-m3",
        protocol="anthropic",
        endpoint="https://opencode.ai/zen/go/v1/messages",
    )
    resolved = selected_profile(changed, state)
    assert (resolved.model, resolved.protocol, resolved.endpoint) == (
        p.model,
        p.protocol,
        p.endpoint,
    )


def test_anthropic_selection_keeps_the_configured_endpoint() -> None:
    p = Config.from_dict(
        {
            "default_profile": "claude",
            "profiles": {
                "claude": {
                    "backend": "anthropic",
                    "model": "claude-sonnet-5-5",
                    "endpoint": "https://gateway.example/v1/messages",
                    "options": {"thinking": {"type": "disabled"}, "temperature": 1},
                }
            },
        }
    ).profiles["claude"]
    state = replace(initial_state("q?", (), "claude"), model=p.model, protocol=p.protocol)
    assert selected_profile(p, state) == p
    switched = replace(state, model="claude-haiku-5-5")
    selected = selected_profile(p, switched)
    assert selected.endpoint == "https://gateway.example/v1/messages"
    assert selected.protocol == "anthropic"
    assert selected.options == {"temperature": 1}
