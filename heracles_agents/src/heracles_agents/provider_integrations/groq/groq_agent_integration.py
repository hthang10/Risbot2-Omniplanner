# ruff: noqa: F811
import json
import logging
from typing import Callable

import tiktoken
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from plum import dispatch

from heracles_agents.agent_functions import (
    call_custom_tool_from_string,
    extract_tag,
)
from heracles_agents.llm_agent import LlmAgent
from heracles_agents.prompt import Prompt
from heracles_agents.provider_integrations.groq.groq_client import GroqClientConfig

logger = logging.getLogger(__name__)


@dispatch
def generate_prompt_for_agent(prompt: Prompt, agent: LlmAgent[GroqClientConfig]):
    if agent.agent_info.tool_interface == "custom":
        # Use custom tool format for Groq
        tool_command = "The following tools can be used to help formulate your answer. To call a tool, response with the function name and arguments between a tool tag, like this: <tool> my_function(arg1=1,arg2=2,arg3='3') </tool>.\n"
        for tool in agent.agent_info.tools.values():
            d = tool.to_custom()
            tool_command += d
        p = prompt
        p.tool_description = tool_command
        return p.to_openai_json()
    return prompt.to_openai_json()


@dispatch
def iterate_messages(agent: LlmAgent[GroqClientConfig], messages: ChatCompletion):
    if messages.choices:
        yield messages.choices[0].message


@dispatch
def is_function_call(agent: LlmAgent[GroqClientConfig], message):
    """Check if message is a tool call"""
    if hasattr(message, 'tool_calls') and message.tool_calls:
        return True
    if hasattr(message, 'content') and message.content and '<tool>' in message.content:
        return True
    return False


@dispatch
def call_function(
    agent: LlmAgent[GroqClientConfig], tool_message: ChatCompletionMessage
):
    available_tools = agent.agent_info.tools
    
    # Handle structured tool calls
    if hasattr(tool_message, 'tool_calls') and tool_message.tool_calls:
        tool_call = tool_message.tool_calls[0]
        name = tool_call.function.name
        args = json.loads(tool_call.function.arguments)
        logger.debug(f"Calling function {name} {args}")
        result = available_tools[name].function(**args)
        logger.debug(f"Result {result}")
        return result
    
    # Handle custom tool format
    if hasattr(tool_message, 'content') and tool_message.content:
        tool_string = extract_tag("tool", tool_message.content)
        return call_custom_tool_from_string(available_tools, tool_string)
    
    raise ValueError(f"Cannot parse tool call from message: {tool_message}")


@dispatch
def make_tool_response(
    agent: LlmAgent[GroqClientConfig],
    tool_call_message: ChatCompletionMessage,
    result,
):
    # For structured tool calls
    if hasattr(tool_call_message, 'tool_calls') and tool_call_message.tool_calls:
        m = {
            "role": "tool",
            "content": str(result),
            "tool_call_id": tool_call_message.tool_calls[0].id,
        }
        return m
    
    # For custom tool format
    m = {"role": "user", "content": f"Output of tool call: {result}"}
    return m


@dispatch
def generate_update_for_history(
    agent: LlmAgent[GroqClientConfig], response: ChatCompletion
) -> list:
    if response.choices:
        return [response.choices[0].message]
    return []


@dispatch
def extract_answer(
    agent: LlmAgent[GroqClientConfig],
    extractor: Callable,
    message: ChatCompletionMessage,
):
    if hasattr(message, 'content') and message.content:
        return extractor(message.content)
    return extractor("")


@dispatch
def get_text_body(response: ChatCompletion):
    if response.choices:
        return get_text_body(response.choices[0].message)
    return ""


@dispatch
def get_text_body(message: ChatCompletionMessage):
    if hasattr(message, 'content') and message.content:
        return message.content
    if hasattr(message, 'tool_calls') and message.tool_calls:
        tool_call = message.tool_calls[0]
        return f"{tool_call.function.name}({tool_call.function.arguments})"
    return ""


@dispatch
def count_message_tokens(agent: LlmAgent[GroqClientConfig], message: dict):
    enc = tiktoken.get_encoding("cl100k_base")
    if "content" in message:
        return len(enc.encode(str(message["content"])))
    total = 0
    for k, v in message.items():
        total += len(enc.encode(str(k))) + len(enc.encode(str(v)))
    return total


@dispatch
def count_message_tokens(agent: LlmAgent[GroqClientConfig], message: ChatCompletionMessage):
    enc = tiktoken.get_encoding("cl100k_base")
    content = get_text_body(message)
    return len(enc.encode(content))


@dispatch
def get_summary_text(agent: LlmAgent[GroqClientConfig], message: ChatCompletionMessage):
    enc = tiktoken.get_encoding("cl100k_base")
    return len(enc.encode(get_text_body(message)))
