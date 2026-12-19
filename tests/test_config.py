import pytest

from src.config import ConfigError, load_config


NAMES = ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")


@pytest.fixture(autouse=True)
def clear_llm_environment(monkeypatch):
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)


def test_load_config(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LLM_BASE_URL=https://example.test/v1\n"
        "LLM_API_KEY=test-key\n"
        "LLM_MODEL=local-model\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LLM_MODEL", "override-model")

    config = load_config(env_file)

    assert config.base_url == "https://example.test/v1"
    assert config.api_key == "test-key"
    assert config.model == "override-model"
    assert "test-key" not in repr(config)


def test_missing_or_blank_configuration(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("LLM_BASE_URL=\nLLM_API_KEY='   '\n", encoding="utf-8")

    with pytest.raises(ConfigError) as error:
        load_config(env_file)

    assert all(name in str(error.value) for name in NAMES)

    # Пустое значение в переменной окружения считается отсутствующим.
    env_file.write_text(
        "LLM_BASE_URL=https://example.test/v1\n"
        "LLM_API_KEY=test-key\n"
        "LLM_MODEL=local-model\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LLM_MODEL", " ")
    with pytest.raises(ConfigError, match="LLM_MODEL"):
        load_config(env_file)
