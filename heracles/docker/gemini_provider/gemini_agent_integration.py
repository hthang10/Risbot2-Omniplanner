"""Gemini agent integration for heracles_agents.

Provides plum dispatch functions for Gemini response types, allowing
the heracles_agents framework to work with Google Gemini models.
"""
# ruff: noqa: F811
import copy
import json
import logging
from typing import Callable

from google.genai.types import GenerateContentResponse, Part
from plum import dispatch

from heracles_agents.llm_agent import LlmAgent
from heracles_agents.prompt import Prompt
from heracles_agents.provider_integrations.gemini.gemini_client import (
    GeminiClientConfig,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Prompt generation
# ---------------------------------------------------------------------------

@dispatch
def generate_prompt_for_agent(prompt: Prompt, agent: LlmAgent[GeminiClientConfig]):
    """Convert prompt to OpenAI-format messages (converted to Gemini in client.call)."""
    p = copy.deepcopy(prompt)
    if agent.agent_info.tool_interface == "custom":
        tool_command = (
            "The following tools can be used to help formulate your answer. "
            "To call a tool, respond with the function name and arguments "
            "between a tool tag, like this: "
            "<tool> my_function(arg1=1,arg2=2,arg3='3') </tool>.\n"
        )
        for tool in agent.agent_info.tools.values():
            d = tool.to_custom()
            tool_command += d
        p.tool_description = tool_command
    return p.to_openai_json()


# ---------------------------------------------------------------------------
# Response iteration
# ---------------------------------------------------------------------------

@dispatch
def iterate_messages(agent: LlmAgent[GeminiClientConfig], response: GenerateContentResponse):
    """Iterate over parts in a Gemini response."""
    if response.candidates:
        for part in response.candidates[0].content.parts:
            yield part


# ---------------------------------------------------------------------------
# Function call detection
# ---------------------------------------------------------------------------

@dispatch
def is_function_call(agent: LlmAgent[GeminiClientConfig], message: Part):
    """Check if a Gemini Part is a function call."""
    return message.function_call is not None


@dispatch
def is_function_call(agent: LlmAgent[GeminiClientConfig], message):
    """Fallback for non-Part messages."""
    if isinstance(message, Part):
        return message.function_call is not None
    return False


@dispatch
def needs_tool_processing(agent: LlmAgent[GeminiClientConfig], message: Part):
    """Check if a Gemini Part needs tool processing."""
    return message.function_call is not None


@dispatch
def needs_tool_processing(agent: LlmAgent[GeminiClientConfig], message):
    """Fallback for non-Part messages."""
    if isinstance(message, Part):
        return message.function_call is not None
    return False


# ---------------------------------------------------------------------------
# Function calling
# ---------------------------------------------------------------------------

@dispatch
def call_function(agent: LlmAgent[GeminiClientConfig], tool_message: Part):
    """Execute a function call from a Gemini Part."""
    available_tools = agent.agent_info.tools
    name = tool_message.function_call.name
    args = (
        dict(tool_message.function_call.args)
        if tool_message.function_call.args
        else {}
    )
    logger.debug(f"Calling function {name} with args {args}")
    result = available_tools[name].function(**args)
    logger.debug(f"Result: {result}")
    return result


# ---------------------------------------------------------------------------
# Tool response creation
# ---------------------------------------------------------------------------

@dispatch
def make_tool_response(
    agent: LlmAgent[GeminiClientConfig], tool_call_message: Part, result
):
    """Create a tool response dict from a Gemini function call result."""
    return {
        "type": "gemini_function_response",
        "name": tool_call_message.function_call.name,
        "output": str(result),
    }


# ---------------------------------------------------------------------------
# History update
# ---------------------------------------------------------------------------

@dispatch
def generate_update_for_history(
    agent: LlmAgent[GeminiClientConfig], response: GenerateContentResponse
) -> list:
    """Convert Gemini response to history entries (dicts in OpenAI-ish format)."""
    updates = []
    if response.candidates:
        for part in response.candidates[0].content.parts:
            if part.function_call:
                entry = {
                    "role": "assistant",
                    "type": "gemini_function_call",
                    "name": part.function_call.name,
                    "args": (
                        dict(part.function_call.args)
                        if part.function_call.args
                        else {}
                    ),
                }
                if getattr(part, "thought_signature", None) is not None:
                    entry["thought_signature"] = part.thought_signature
                if getattr(part, "thought", None) is not None:
                    entry["thought"] = part.thought
                updates.append(entry)
            elif part.text:
                entry = {"role": "assistant", "content": part.text}
                if getattr(part, "thought_signature", None) is not None:
                    entry["thought_signature"] = part.thought_signature
                if getattr(part, "thought", None) is not None:
                    entry["thought"] = part.thought
                updates.append(entry)
    return updates


@dispatch
def generate_update_for_history(
    agent: LlmAgent[GeminiClientConfig], response: list
) -> list:
    """Pass through list updates (tool responses)."""
    return response


# ---------------------------------------------------------------------------
# Answer tool detection
# ---------------------------------------------------------------------------

@dispatch
def is_answer_tool_call(agent: LlmAgent[GeminiClientConfig], message: Part):
    """Check if a Gemini Part calls an answer/terminal tool."""
    if message.function_call is None:
        return False
    name = message.function_call.name
    if name in agent.agent_info.tools:
        tool = agent.agent_info.tools[name]
        # Check common attributes that mark terminal/answer tools
        return getattr(tool, "is_terminal", False)
    return False


@dispatch
def is_answer_tool_call(agent: LlmAgent[GeminiClientConfig], message):
    """Fallback for non-Part messages."""
    if isinstance(message, Part):
        return is_answer_tool_call(agent, message)
    return False


# ---------------------------------------------------------------------------
# Answer extraction
# ---------------------------------------------------------------------------

@dispatch
def extract_answer(
    agent: LlmAgent[GeminiClientConfig], extractor: Callable, message: Part
):
    """Extract answer from a Gemini Part."""
    if message.text:
        return extractor(message.text)
    elif message.function_call:
        args = (
            dict(message.function_call.args) if message.function_call.args else {}
        )
        return extractor(json.dumps(args))
    return None


@dispatch
def extract_answer(
    agent: LlmAgent[GeminiClientConfig], extractor: Callable, message: dict
):
    """Extract answer from a dict message."""
    content = message.get("content", "")
    if content:
        return extractor(content)
    return None


@dispatch
def extract_answer(
    agent: LlmAgent[GeminiClientConfig], extractor: Callable, message
):
    """Fallback extract_answer for generic objects."""
    if isinstance(message, dict):
        return extract_answer(agent, extractor, message)
    elif isinstance(message, Part):
        return extract_answer(agent, extractor, message)
    return None


# ---------------------------------------------------------------------------
# Text body extraction
# ---------------------------------------------------------------------------

@dispatch
def get_text_body(message: Part):
    """Get text body from a Gemini Part."""
    if message.text:
        return message.text
    elif message.function_call:
        args = (
            dict(message.function_call.args) if message.function_call.args else {}
        )
        return f"{message.function_call.name}({json.dumps(args)})"
    return ""


@dispatch
def get_text_body(message: dict):
    """Get text body from a message dict."""
    if "content" in message and message["content"]:
        return message["content"]
    elif "output" in message:
        return str(message["output"])
    return str(message)


@dispatch
def get_text_body(response: GenerateContentResponse):
    """Get text summary from a Gemini response."""
    if not response.candidates:
        return ""
    texts = []
    for part in response.candidates[0].content.parts:
        if part.text:
            texts.append(part.text)
        elif part.function_call:
            args = (
                dict(part.function_call.args) if part.function_call.args else {}
            )
            texts.append(f"{part.function_call.name}({json.dumps(args)})")
    return "\n".join(texts)


# ---------------------------------------------------------------------------
# Token counting (approximate)
# ---------------------------------------------------------------------------

@dispatch
def count_message_tokens(agent: LlmAgent[GeminiClientConfig], message: dict):
    """Approximate token count for a message dict."""
    text = str(message)
    return len(text) // 4  # rough approximation


@dispatch
def count_message_tokens(agent: LlmAgent[GeminiClientConfig], message):
    """Approximate token count for any message type."""
    text = str(message)
    return len(text) // 4
