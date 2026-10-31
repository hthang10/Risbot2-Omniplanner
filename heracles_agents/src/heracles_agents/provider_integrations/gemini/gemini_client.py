"""Gemini client integration for heracles_agents.

Uses the google-genai SDK to call Google Gemini models via Google AI Studio.
Converts OpenAI-format messages and tools to Gemini format transparently.
"""
import logging
from typing import Literal

from google import genai
from google.genai import types as genai_types
from pydantic import Field, PrivateAttr, SecretStr
from pydantic_settings import BaseSettings

logger = logging.getLogger(__name__)


def _convert_messages_to_gemini(messages):
    """Convert OpenAI-format message history to Gemini format.

    Returns (system_instruction, contents) tuple.
    """
    system_parts = []
    contents = []

    for msg in messages:
        if isinstance(msg, dict):
            role = msg.get("role", "")
            content = msg.get("content", "")
            msg_type = msg.get("type", "")

            # System/developer messages -> system instruction
            if role in ("developer", "system"):
                if content:
                    system_parts.append(content)

            # User messages
            elif role == "user":
                contents.append(
                    genai_types.Content(
                        role="user", parts=[genai_types.Part(text=content)]
                    )
                )

            # Assistant/model text messages
            elif role in ("assistant", "model") and msg_type != "gemini_function_call":
                contents.append(
                    genai_types.Content(
                        role="model", parts=[genai_types.Part(text=content)]
                    )
                )

            # Gemini function call (stored in history by generate_update_for_history)
            elif (
                role in ("assistant", "model") and msg_type == "gemini_function_call"
            ):
                fc = genai_types.FunctionCall(
                    name=msg["name"],
                    args=msg.get("args", {}),
                )
                part_kwargs = {"function_call": fc}
                if "thought_signature" in msg:
                    part_kwargs["thought_signature"] = msg["thought_signature"]
                if "thought" in msg:
                    part_kwargs["thought"] = msg["thought"]
                contents.append(
                    genai_types.Content(
                        role="model",
                        parts=[genai_types.Part(**part_kwargs)],
                    )
                )

            # Gemini function response (stored in history by make_tool_response)
            elif msg_type == "gemini_function_response":
                fr = genai_types.Part.from_function_response(
                    name=msg["name"],
                    response={"result": msg.get("output", "")},
                )
                contents.append(genai_types.Content(role="user", parts=[fr]))

            # OpenAI-style function_call_output (fallback compatibility)
            elif msg_type == "function_call_output":
                fr = genai_types.Part.from_function_response(
                    name=msg.get("call_id", "unknown"),
                    response={"result": msg.get("output", "")},
                )
                contents.append(genai_types.Content(role="user", parts=[fr]))

        elif hasattr(msg, "role") and hasattr(msg, "parts"):
            # Handle raw Gemini Content objects if any are stored directly
            contents.append(msg)

    # Merge consecutive same-role contents (Gemini requires alternating roles)
    merged = []
    for c in contents:
        if merged and merged[-1].role == c.role:
            merged[-1].parts.extend(c.parts)
        else:
            merged.append(c)

    system_instruction = "\n\n".join(system_parts) if system_parts else None
    return system_instruction, merged


def _clean_schema(schema):
    """Recursively remove keys that Gemini API rejects in function schemas."""
    if isinstance(schema, dict):
        cleaned = {}
        for k, v in schema.items():
            if k in ("additionalProperties", "additional_properties", "$schema", "title"):
                continue
            cleaned[k] = _clean_schema(v)
        return cleaned
    elif isinstance(schema, list):
        return [_clean_schema(item) for item in schema]
    return schema


def _convert_tools_to_gemini(openai_tools):
    """Convert OpenAI Responses API format tools to Gemini FunctionDeclarations.

    Handles both OpenAI Responses API format:
      {"type": "function", "name": "...", "description": "...", "parameters": {...}}
    and Chat Completions format:
      {"type": "function", "function": {"name": "...", ...}}
    """
    if not openai_tools:
        return None

    function_declarations = []
    for tool in openai_tools:
        if isinstance(tool, dict):
            name = tool.get("name", "")
            description = tool.get("description", "")
            parameters = tool.get("parameters", None)

            # Handle nested "function" key (Chat Completions format)
            if "function" in tool:
                func = tool["function"]
                name = func.get("name", name)
                description = func.get("description", description)
                parameters = func.get("parameters", parameters)

            if parameters:
                parameters = _clean_schema(parameters)

            if name:
                fd = genai_types.FunctionDeclaration(
                    name=name,
                    description=description,
                    parameters=parameters,
                )
                function_declarations.append(fd)
        else:
            # Handle object-style tools (e.g., Pydantic models)
            name = getattr(tool, "name", "")
            description = getattr(tool, "description", "")
            parameters = getattr(tool, "parameters", None)
            if hasattr(parameters, "model_dump"):
                parameters = parameters.model_dump()

            if parameters:
                parameters = _clean_schema(parameters)

            if name:
                fd = genai_types.FunctionDeclaration(
                    name=name,
                    description=description,
                    parameters=parameters,
                )
                function_declarations.append(fd)

    if function_declarations:
        return [genai_types.Tool(function_declarations=function_declarations)]
    return None


class GeminiClientConfig(BaseSettings):
    """Client configuration for Google Gemini (Google AI Studio)."""

    client_type: Literal["gemini"] = "gemini"
    timeout: int = 60
    auth_key: SecretStr = Field(alias="HERACLES_GEMINI_API_KEY", exclude=True)
    _client: object = PrivateAttr()

    def __init__(self, **data):
        super().__init__(**data)
        self._client = genai.Client(api_key=self.auth_key.get_secret_value())

    def call(self, model_info, tools, response_format, messages):
        """Call Gemini API with converted messages and tools."""
        system_instruction, contents = _convert_messages_to_gemini(messages)
        gemini_tools = _convert_tools_to_gemini(tools)

        config_kwargs = {
            "temperature": model_info.temperature,
        }
        if system_instruction:
            config_kwargs["system_instruction"] = system_instruction
        if gemini_tools:
            config_kwargs["tools"] = gemini_tools

        config = genai_types.GenerateContentConfig(**config_kwargs)

        # Ensure we have at least some content
        if not contents:
            contents = [
                genai_types.Content(
                    role="user",
                    parts=[genai_types.Part(text="Hello")],
                )
            ]

        logger.debug(f"Calling Gemini model {model_info.model}")
        response = self._client.models.generate_content(
            model=model_info.model,
            contents=contents,
            config=config,
        )
        return response
