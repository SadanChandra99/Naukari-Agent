from __future__ import annotations

from app.ai import ollama_manager as om


def test_native_keeps_the_configured_url(monkeypatch):
    monkeypatch.setattr(om, "in_container", lambda: False)
    monkeypatch.setattr(om, "_tags", lambda u: [] if u == "http://localhost:11434" else None)
    assert om.resolve_ollama_url("http://localhost:11434") == "http://localhost:11434"


def test_in_a_container_the_host_ollama_is_found(monkeypatch):
    monkeypatch.setattr(om, "in_container", lambda: True)
    monkeypatch.setattr(om, "_default_gateway", lambda: "")
    monkeypatch.setattr(om, "_tags", lambda u: ["llama3.2:3b"] if u == "http://host.docker.internal:11434" else None)
    assert om.resolve_ollama_url("http://localhost:11434") == "http://host.docker.internal:11434"
    monkeypatch.setattr(om, "_tags", lambda u: [] if u == "http://host.containers.internal:11434" else None)  # Podman
    assert om.resolve_ollama_url("http://host.docker.internal:11434") == "http://host.containers.internal:11434"
    monkeypatch.setattr(om, "_tags", lambda u: [] if u == "http://ollama:11434" else None)  # the compose service
    assert om.resolve_ollama_url("http://localhost:11434") == "http://ollama:11434"


def test_nothing_reachable_returns_the_configured_url_without_raising(monkeypatch):
    monkeypatch.setattr(om, "in_container", lambda: True)
    monkeypatch.setattr(om, "_default_gateway", lambda: "172.17.0.1")
    monkeypatch.setattr(om, "_tags", lambda u: None)
    assert om.resolve_ollama_url("http://localhost:11434") == "http://localhost:11434"


def test_an_installed_model_is_used_instead_of_downloading_gigabytes(monkeypatch):
    monkeypatch.setattr(om, "_tags", lambda u: ["nomic-embed-text:latest", "qwen2.5:7b", "llama3.1:8b"])
    assert om.choose_model("http://x", "llama3.1:8b") == "llama3.1:8b"          # the wanted one is installed
    monkeypatch.setattr(om, "_tags", lambda u: ["nomic-embed-text:latest", "qwen2.5:7b"])
    assert om.choose_model("http://x", "llama3.1:8b") == "qwen2.5:7b"           # another chat model beats a multi-GB download; embeddings never
    monkeypatch.setattr(om, "_tags", lambda u: ["nomic-embed-text:latest"])
    assert om.choose_model("http://x", "llama3.1:8b") == "llama3.1:8b"          # nothing usable: keep the wish (it gets pulled)
    monkeypatch.setattr(om, "_tags", lambda u: None)
    assert om.choose_model("http://x", "llama3.1:8b") == "llama3.1:8b"
