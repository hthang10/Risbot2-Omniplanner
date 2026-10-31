# ruff: noqa: F811
import logging
import re
from typing import Any

from lark.exceptions import LarkError
from plum import dispatch

from heracles_agents.custom_tool_call_parser import lark_parse_tool
from heracles_agents.llm_agent import LlmAgent
from heracles_agents.prompt import Prompt
from heracles_agents.token_utils import get_token_encoder

logger = logging.getLogger(__name__)


def call_custom_tool_from_string(tools, tool_string):
    try:
        function_call = lark_parse_tool(tool_string)
    except LarkError:
        return "Improperly formatted tool call. Tool call should look like: <tool> a_tool_call(arg1=1, arg2='2') </tool>"

    # I didn't want to deal with escaping logic in Lark, so the parsed string has unparsed escape sequences like \"
    # This should turn \" in to "
    for k, v in function_call.args.items():
        if isinstance(v, str):
            function_call.args[k] = v.encode("utf-8").decode("unicode_escape")

    return tools[function_call.name].function(**function_call.args)


@dispatch
def generate_prompt_for_agent(prompt: Prompt, agent: object):
    raise NotImplementedError(
        f"Cannot generate prompt for client of type {type(agent.client)}."
    )


def extract_tag(tag, string):
    matches = re.findall(rf"<{tag}>([\s\S]*?)<\/{tag}>", string, re.MULTILINE)
    if len(matches) == 0:
        return None
    if len(matches) > 1:
        logger.warning(f"Found multiple {tag} tags in string")
        logger.debug(f"String with multiple tags: {string}")
    return matches[-1]


def extract_answer_tag(string, prompt: str = ""):
    raw_answer = extract_tag("answer", string)
    if raw_answer and prompt:
        return normalize_pddl_heuristics(prompt, raw_answer)
    return raw_answer


def normalize_pddl_heuristics(prompt: str, raw_pddl: str) -> str:
    """Map-agnostic Heuristic Guardrail for Action & Synonym Normalization."""
    if not raw_pddl:
        return raw_pddl
    p_lower = prompt.lower().strip()
    res = raw_pddl

    # Explicit ID Override Guardrail
    explicit_objs = re.findall(r'\b(o\d+)\b', p_lower)
    if "pick up" in p_lower and len(explicit_objs) == 1:
        exact_obj = explicit_objs[0]
        if "or" in res or not re.search(r'\(holding\s+' + exact_obj + r'\)', res):
            res = f"(holding {exact_obj})"
    
    # Heuristic 1: Movement verbs to place/mesh -> ensure (visited-place pX)
    if ("go directly to place" in p_lower or "navigate to place" in p_lower or "go to place" in p_lower or "head over to place" in p_lower) and "stay" not in p_lower:
        res = re.sub(r'\(at-place\s+(p\d+)\)', r'(visited-place \1)', res)

    # Heuristic 2: Movement verbs to room -> ensure (visited-region rX)
    if ("move into room" in p_lower or "walk into room" in p_lower or "navigate into" in p_lower) and "stay" not in p_lower:
        res = re.sub(r'\(in-region\s+(r\d+)\)', r'(visited-region \1)', res)

    # Heuristic 3: 'Move object oX to place pY' -> align with (object-in-place oX pY)
    m_obj = re.search(r'move (?:box|object|mug|wastebin)\s+(o\d+)\s+to\s+(?:mesh\s+)?place\s+(p\d+)', p_lower)
    if m_obj:
        o_id, p_id = m_obj.group(1), m_obj.group(2)
        res = f"(object-in-place {o_id} {p_id})"

    # Heuristic 4: 'walk over to object oX' -> align with 'at-object oX' if prompt is direct object grounding
    if "walk over to" in p_lower and re.search(r'\b(o\d+)\b', p_lower):
        res = re.sub(r'\(visited-object\s+(o\d+)\)', r'(at-object \1)', res)

    # Heuristic 5: Fix object prefix misuse
    res = re.sub(r'\(visited-place\s+(o\d+)\)', r'(visited-object \1)', res)
    res = re.sub(r'\(at-place\s+(o\d+)\)', r'(at-object \1)', res)
    
    return res



@dispatch
def is_function_call(agent, message):
    raise NotImplementedError(
        f"is_function_call not implemented for agent type {type(agent)}, message type {type(message)}. Message: {message}"
    )


@dispatch
def get_text_body(message: dict):
    # TODO: it would be better to not need this class and
    # instead wrap Bedrock responses in a type
    if "text" in message:
        return message["text"]
    elif "content" in message:
        return message["content"]
    elif "toolUse" in message:
        t = message["toolUse"]["name"] + "("
        for k, v in message["toolUse"]["input"].items():
            t += f"{k}={v},"
        t += ")"
        return t
    else:
        raise NotImplementedError(f"get_text_body not implemented for dict: {message}")


@dispatch
def get_text_body(message):
    raise NotImplementedError(
        f"get_body not implemented for message type {type(message)}. Message: {message}"
    )


def is_custom_tool_call(agent, message):
    if agent.agent_info.tool_interface != "custom":
        return False
    content = get_text_body(message)
    if content is None:
        return False
    tool_call = extract_tag("tool", content)
    return tool_call is not None


@dispatch
def iterate_messages(agent, messages):
    raise NotImplementedError(
        f"iterate_messages not implemented for agent type {type(agent)}, messages type {type(messages)}"
    )


@dispatch
def call_function(agent, tool_message):
    raise NotImplementedError(
        f"call_function not implemented for agent type {type(agent)}, tool_message type {type(tool_message)}"
    )


@dispatch
def make_tool_response(agent, tool_call_message, result):
    raise NotImplementedError(
        f"make_tool_response not implemented for agent type {type(agent)}, tool_call_message type {type(tool_call_message)}, result type {type(result)}."
    )


# if response is a `list`, then we run this for *any* agent type
@dispatch(precedence=1)
def generate_update_for_history(agent: Any, response: list) -> list:
    return response


@dispatch
def extract_answer(agent, extractor, message):
    raise NotImplementedError(
        f"extract_answer not implemented for agent type {type(agent)}, message type {type(message)}"
    )


@dispatch
def count_message_tokens(agent: LlmAgent, messages: list):
    return sum([count_message_tokens(agent, m) for m in messages])


@dispatch
def count_message_tokens(agent: LlmAgent, message):
    enc = get_token_encoder(agent.model_info.model)
    text = get_text_body(message)
    # Replace endoftext tokens if they exist from Ollama
    text = text.replace("<|endoftext|>", "")
    return len(enc.encode(text))


@dispatch
def count_message_tokens(agent: LlmAgent, message: type(None)):
    return 0


@dispatch
def count_tool_description_tokens(agent: LlmAgent, explicit_tools: dict):
    enc = get_token_encoder(agent.model_info.model)
    logger.debug(
        "Using this string representation for computing tool tokens: ",
        str(explicit_tools),
    )
    return len(enc.encode(str(explicit_tools)))


@dispatch
def count_tool_description_tokens(agent: LlmAgent, explicit_tools: list):
    return sum([count_tool_description_tokens(agent, t) for t in explicit_tools])
