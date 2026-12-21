"""MCP server surface, CIK fallback, and configuration."""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp import Client

from finmcp_eval import config, server
from finmcp_eval.agent import server_parameters
from finmcp_eval.server import find_fact
from finmcp_eval.schemas import FactArgs, TOOL_SPECS
from finmcp_eval.sec import SecError

from conftest import TEST_CIK

ROOT = Path(__file__).resolve().parents[1]


async def test_server_exposes_exactly_two_tools():
    async with Client(server.mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {"get_financial_fact", "calculate"}
    assert set(tools["get_financial_fact"].input_schema["required"]) == {"ticker", "metric", "fiscal_year"}


async def test_fact_tool_end_to_end_over_mcp(make_sec_client, calendar_doc):
    sec, requests = make_sec_client(calendar_doc)
    server.set_sec_client(sec)
    try:
        async with Client(server.mcp) as client:
            r = await client.call_tool("get_financial_fact", {"ticker": "TEST", "metric": "revenue", "fiscal_year": 2024})
            again = await client.call_tool("get_financial_fact", {"ticker": "TEST", "metric": "revenue", "fiscal_year": 2023})
            missing = await client.call_tool("get_financial_fact", {"ticker": "NOPE", "metric": "revenue", "fiscal_year": 2023})
    finally:
        server.set_sec_client(None)
    assert not r.is_error and r.structured_content["value"] == 1200
    assert again.structured_content["value"] == 1000
    assert len(requests) == 2  # Ticker map + facts, then served from memory/disk.
    assert missing.is_error and "not found" in missing.content[0].text


async def test_missing_sec_contact_is_a_clear_tool_error(monkeypatch):
    monkeypatch.delenv("SEC_CONTACT_NAME", raising=False)
    monkeypatch.delenv("SEC_CONTACT_EMAIL", raising=False)
    server.set_sec_client(None)
    async with Client(server.mcp) as client:
        r = await client.call_tool("get_financial_fact", {"ticker": "TEST", "metric": "revenue", "fiscal_year": 2023})
    assert r.is_error and "SEC_CONTACT_NAME" in r.content[0].text


def test_server_subprocess_env_excludes_api_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-key")
    monkeypatch.setenv("SEC_CONTACT_NAME", "Jane")
    monkeypatch.setenv("SEC_CONTACT_EMAIL", "jane@example.com")
    params = server_parameters()
    assert "GEMINI_API_KEY" not in params.env
    assert params.env["SEC_CONTACT_EMAIL"] == "jane@example.com"
    assert params.args == ["-m", "finmcp_eval.server"]


@pytest.mark.parametrize(
    "name,email,ok",
    [("Jane Doe", "jane@example.com", True), ("", "jane@example.com", False), ("Jane", "nope", False), ("Ja\r\nne", "j@e.com", False)],
)
def test_sec_user_agent_validation(monkeypatch, name, email, ok):
    monkeypatch.setenv("SEC_CONTACT_NAME", name)
    monkeypatch.setenv("SEC_CONTACT_EMAIL", email)
    if ok:
        assert config.sec_user_agent() == f"{name} {email}"
    else:
        with pytest.raises(config.ConfigError):
            config.sec_user_agent()


@pytest.mark.parametrize("host", ["http://evil.com:11434", "https://127.0.0.1:11434", "http://127.0.0.1:11434/x"])
def test_ollama_host_must_be_local(monkeypatch, host):
    monkeypatch.setenv("OLLAMA_HOST", host)
    with pytest.raises(config.ConfigError):
        config.ollama_host()


# --- CIK argument and fallback -----------------------------------------------------


def test_cik_is_optional_in_both_schemas():
    schema = TOOL_SPECS["get_financial_fact"].json_schema()
    assert schema["required"] == ["ticker", "metric", "fiscal_year"]
    assert schema["properties"]["cik"]["type"] == "integer"
    assert "anyOf" not in schema["properties"]["cik"]  # Plain type, accepted by Gemini's schema.


def test_unknown_ticker_suggests_cik(make_sec_client, calendar_doc):
    sec, _ = make_sec_client(calendar_doc)
    with pytest.raises(SecError, match="pass its CIK"):
        find_fact(sec, FactArgs(ticker="OLDCO", metric="revenue", fiscal_year=2023))


def test_cik_fallback_finds_a_company_whose_ticker_is_gone(make_sec_client, calendar_doc):
    sec, requests = make_sec_client(calendar_doc)
    r = find_fact(sec, FactArgs(ticker="OLDCO", metric="revenue", fiscal_year=2023, cik=TEST_CIK))
    assert r["status"] == "ok" and r["value"] == 1000
    assert "given CIK" in r["company_lookup"]
    assert not any("company_tickers" in u for u in requests)  # No ticker lookup needed.


async def test_cik_over_mcp(make_sec_client, calendar_doc):
    sec, _ = make_sec_client(calendar_doc)
    server.set_sec_client(sec)
    try:
        async with Client(server.mcp) as client:
            r = await client.call_tool(
                "get_financial_fact", {"ticker": "OLDCO", "metric": "revenue", "fiscal_year": 2023, "cik": TEST_CIK}
            )
            bad = await client.call_tool(
                "get_financial_fact", {"ticker": "OLDCO", "metric": "revenue", "fiscal_year": 2023, "cik": 0}
            )
    finally:
        server.set_sec_client(None)
    assert not r.is_error and r.structured_content["value"] == 1000
    assert bad.is_error


@pytest.mark.parametrize("cik", ["12a", -5, 10**10, True, 1.5])
def test_invalid_cik_rejected(cik):
    with pytest.raises(ValueError):
        FactArgs(ticker="TEST", metric="revenue", fiscal_year=2023, cik=cik)


def test_network_failure_is_not_reported_as_unknown_ticker(make_sec_client):
    import httpx

    def down(request):
        raise httpx.ConnectError("blocked")

    sec, _ = make_sec_client(handler=down)
    with pytest.raises(SecError) as e:
        find_fact(sec, FactArgs(ticker="MMM", metric="revenue", fiscal_year=2018))
    assert "ConnectError" in str(e.value) and "pass its CIK" not in str(e.value)
