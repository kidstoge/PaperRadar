from __future__ import annotations

from radar import llm


def test_save_settings_preserves_key_and_masks(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "SETTINGS_PATH", tmp_path / "api.json")
    llm.save_settings(
        {
            "enabled": True,
            "protocol": "openai_compatible",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
            "api_key": "sk-test-secret-123456",
            "max_calls_per_run": 7,
        }
    )
    loaded = llm.load_settings()
    assert loaded.api_key == "sk-test-secret-123456"
    assert loaded.model == "deepseek-chat"
    assert loaded.enabled
    ui = llm.settings_for_ui()
    assert ui["ready"] and ui["has_key"]
    assert ui["key_masked"] != "sk-test-secret-123456"
    # 空字符串表示保留现有 Key
    llm.save_settings({"model": "deepseek-reasoner", "api_key": ""})
    loaded2 = llm.load_settings()
    assert loaded2.api_key == "sk-test-secret-123456"
    assert loaded2.model == "deepseek-reasoner"
    # 显式清除
    llm.save_settings({"clear_key": True})
    assert llm.load_settings().api_key == ""


def test_protocol_endpoints(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "SETTINGS_PATH", tmp_path / "api.json")
    cases = [
        ("openai_compatible", "https://api.deepseek.com", "deepseek-chat", "https://api.deepseek.com/chat/completions"),
        ("openai_compatible", "https://api.openai.com/v1", "gpt-4o-mini", "https://api.openai.com/v1/chat/completions"),
        ("anthropic", "https://api.anthropic.com", "claude-3-5-sonnet-latest", "https://api.anthropic.com/v1/messages"),
        ("gemini", "https://generativelanguage.googleapis.com", "gemini-2.0-flash", "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent"),
        ("ollama", "http://127.0.0.1:11434", "qwen2.5:7b", "http://127.0.0.1:11434/api/chat"),
    ]
    for protocol, base_url, model, expected in cases:
        settings = llm.LLMSettings(
            enabled=True, protocol=protocol, base_url=base_url, model=model, api_key="x"
        )
        assert llm.LLMClient(settings)._endpoint() == expected
