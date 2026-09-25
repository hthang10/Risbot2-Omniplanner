FROM ros:jazzy-ros-base

RUN apt-get update
RUN apt-get install -y git python3-pip
COPY heracles/examples/scene_graphs/example_dsg.json example_dsg.json
RUN git clone https://github.com/GoldenZephyr/heracles_agents.git
RUN pip install --ignore-installed --break-system-packages ./heracles_agents[all]

# Install Google Gemini SDK
RUN pip install --ignore-installed --break-system-packages google-genai

# Copy and register Gemini provider
COPY docker/gemini_provider /gemini_provider
COPY docker/register_gemini_provider.py /register_gemini_provider.py
RUN python3 /register_gemini_provider.py

# Copy Gemini agent config and prompt (overrides defaults)
COPY docker/agent_config_gemini.yaml /heracles_agents/examples/chatdsg/agent_config.yaml
COPY docker/agent_prompt_gemini.yaml /heracles_agents/examples/chatdsg/agent_prompt.yaml

WORKDIR /heracles_agents/examples/chatdsg
