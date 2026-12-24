# Seconded — local meeting transcription & summarization
# Copyright (C) 2026 Seconded contributors
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.

import argparse

import pytest

import server
import summarize
import translate


@pytest.fixture
def slots(monkeypatch):
    for name in ("SUMMARY_API_URL", "LM_STUDIO_URL", "LM_STUDIO_MODEL",
                 "SECONDED_LLM_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(summarize, "LMSTUDIO_URL",
                        "http://127.0.0.1:8080/v1/chat/completions")
    monkeypatch.setattr(summarize, "MODEL", "local-model")
    monkeypatch.setattr(translate, "LLM_URL", None)
    monkeypatch.setattr(translate, "LLM_MODEL", None)
    return argparse.Namespace(llm_install="off", llm_launch=None,
                              summary_url=None, summary_model=None,
                              llm_url=None, llm_model=None)


def test_disabled_slots_refuse_without_network(slots, monkeypatch):
    def forbid(*args, **kwargs):
        pytest.fail("disabled LLM contacted an endpoint")

    monkeypatch.setattr(summarize.requests, "get", forbid)
    monkeypatch.setattr(summarize.requests, "post", forbid)
    monkeypatch.setenv("LM_STUDIO_MODEL", "explicit-model-without-endpoint")
    server._configure_llm_slots(slots)

    assert not translate.is_available()
    assert "unavailable" in translate.probe()
    with server.app.test_client() as client:
        assert not client.get("/api/state").get_json()["models"]["summary_url"]
        assert not client.get("/api/translate").get_json()["available"]
        assert client.post("/api/translate/text", json={
            "text": "synthetic transcript", "target": "es"
        }).status_code == 409
    with pytest.raises(RuntimeError, match="unavailable"):
        summarize.summarize("synthetic transcript")
    with pytest.raises(RuntimeError, match="unavailable"):
        translate.translate("synthetic transcript", target="es")
    with pytest.raises(RuntimeError, match="unavailable"):
        translate.chat_stream([], lambda token: None)


@pytest.mark.parametrize("legacy", [False, True])
def test_explicit_summary_still_serves_translation(slots, monkeypatch, legacy):
    endpoint = "http://local.invalid/v1/chat/completions"
    if legacy:
        monkeypatch.setenv("LM_STUDIO_URL", endpoint)
    else:
        slots.summary_url = endpoint
    server._configure_llm_slots(slots)
    assert summarize.LMSTUDIO_URL == endpoint
    assert translate.chat_endpoint()[0] == endpoint


def test_translation_only_does_not_enable_default_summary(slots, monkeypatch):
    endpoint = "http://local.invalid/v1/chat/completions"
    slots.llm_url = endpoint
    server._configure_llm_slots(slots)
    assert not summarize.LMSTUDIO_URL
    assert translate.chat_endpoint()[0] == endpoint
    assert translate.is_available()

def test_explicit_endpoint_can_still_be_used(slots, monkeypatch):
    from unittest.mock import Mock

    endpoint = "http://local.invalid/v1/chat/completions"
    slots.summary_url = endpoint
    server._configure_llm_slots(slots)
    response = Mock(status_code=200)
    response.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
    post = Mock(return_value=response)
    monkeypatch.setattr(summarize.requests, "post", post)
    assert summarize._post_chat({}, timeout=1) == response.json.return_value
    assert translate.translate("synthetic transcript", target="es") == "ok"
    assert [call.args[0] for call in post.call_args_list] == [endpoint, endpoint]


def test_auto_setup_keeps_existing_default(slots):
    slots.llm_install = "auto"
    server._configure_llm_slots(slots)
    assert summarize.LMSTUDIO_URL == "http://127.0.0.1:8080/v1/chat/completions"
