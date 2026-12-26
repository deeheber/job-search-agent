import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock, patch

import httpx2
import pytest
from anthropic import AsyncAnthropic

from src.agentcore_app import run_job_search


@pytest.fixture(autouse=True)
def local_environment(tavily_client: Mock) -> Iterator[None]:
    with patch.dict(
        "os.environ",
        {
            "TAVILY_API_KEY": "test-tavily-key",
            "ANTHROPIC_API_KEY": "test-anthropic-key",
            "AWS_DEFAULT_REGION": "us-west-2",
            "AWS_EC2_METADATA_DISABLED": "true",
        },
        clear=True,
    ):
        yield


def test_search_with_anthropic() -> None:
    """Parse a mocked HTTP stream through the real Anthropic SDK and agent."""
    events = [
        {
            "type": "message_start",
            "message": {
                "id": "test-message",
                "type": "message",
                "role": "assistant",
                "model": "test-model",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 0},
            },
        },
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "No jobs found"},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 1},
        },
        {"type": "message_stop"},
    ]
    body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    transport = httpx2.MockTransport(
        lambda _: httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=body,
        )
    )

    async def search() -> dict[str, Any]:
        async with AsyncAnthropic(
            api_key="test-anthropic-key",
            http_client=httpx2.AsyncClient(transport=transport),
        ) as client:
            with patch("anthropic.AsyncAnthropic", return_value=client):
                return await run_job_search("Example", "Engineer", "Remote")

    result = asyncio.run(search())

    assert result["status"] == "success"
    assert result["response"].strip() == "No jobs found"
    assert result["search_criteria"] == {
        "company": "Example",
        "title": "Engineer",
        "location": "Remote",
    }


def test_search_with_bedrock_keeps_history_append_only() -> None:
    """The API rejects replayed thinking blocks when any message before them has changed."""

    started = datetime(2026, 11, 8, 12, tzinfo=UTC)
    requests: list[list[dict[str, Any]]] = []
    responses: list[dict[str, Any]] = [
        {
            "stream": [
                {"messageStart": {"role": "assistant"}},
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 0,
                        "delta": {"reasoningContent": {"signature": "test-signature"}},
                    }
                },
                {"contentBlockStop": {"contentBlockIndex": 0}},
                {
                    "contentBlockStart": {
                        "contentBlockIndex": 1,
                        "start": {
                            "toolUse": {"toolUseId": "search", "name": "tavily_search"},
                        },
                    }
                },
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": 1,
                        "delta": {"toolUse": {"input": '{"query":"Example jobs"}'}},
                    }
                },
                {"contentBlockStop": {"contentBlockIndex": 1}},
                {"messageStop": {"stopReason": "tool_use"}},
            ]
        },
        {
            "stream": [
                {"messageStart": {"role": "assistant"}},
                {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "No jobs found"}}},
                {"contentBlockStop": {"contentBlockIndex": 0}},
                {"messageStop": {"stopReason": "end_turn"}},
            ]
        },
    ]

    def converse_stream(**request: Any) -> dict[str, Any]:
        requests.append(
            [
                {**message, "content": [b for b in message["content"] if "cachePoint" not in b]}
                for message in request["messages"]
            ]
        )
        return responses[len(requests) - 1]

    client = Mock()
    client.converse_stream.side_effect = converse_stream
    with (
        patch.dict("os.environ", {"MODEL_PROVIDER": "bedrock"}),
        patch("boto3.session.Session.client", return_value=client),
        patch("src.agentcore_app.datetime") as clock,
    ):
        clock.now.return_value = started
        result = asyncio.run(run_job_search("Example", "", ""))

    assert result["status"] == "success"
    assert result["response"].strip() == "No jobs found"
    first, second = requests
    assert f"<current_time>{started.isoformat()}</current_time>" in json.dumps(first)
    assert second[: len(first)] == first
    reasoning = second[1]["content"][0]["reasoningContent"]["reasoningText"]
    assert reasoning["signature"] == "test-signature"
    tool_result = next(
        block["toolResult"] for block in second[-1]["content"] if "toolResult" in block
    )
    assert tool_result["toolUseId"] == "search"
    assert tool_result["content"][0]["text"] == "No jobs found"
