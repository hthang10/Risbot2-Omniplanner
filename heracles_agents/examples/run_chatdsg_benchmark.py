#!/usr/bin/env python3
"""
ChatDSG Native Benchmark Evaluation Runner
-------------------------------------------
Uses ChatDSG's native framework (ExperimentDescription & pipelines)
to evaluate natural language prompts against natural_pddl_eval_benchmark.yaml
using ChatDSG's built-in prompt engineering and scene graph context.
"""

import sys
import yaml
import logging
from pathlib import Path

# Add src to path
sys.path.append(str(Path(__file__).resolve().parent.parent / "src"))

from heracles_agents.experiment_definition import ExperimentDescription
from heracles_agents.summarize_results import display_experiment_results
from heracles_agents.llm_interface import AnalyzedExperiment

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def main():
    exp_file = Path(__file__).parent / "experiments" / "chatdsg_natural_pddl_experiment.yaml"
    print(f"\n=======================================================")
    print(f"🚀 Running Native ChatDSG Evaluation Framework")
    print(f"Config File: {exp_file}")
    print(f"=======================================================\n")

    heracles_path = str(Path(__file__).resolve().parent.parent)

    # Set environment variable HERACLES_AGENTS_PATH so Pydantic loaders can resolve it
    import os
    os.environ["HERACLES_AGENTS_PATH"] = heracles_path

    with open(exp_file, "r") as f:
        raw_config = yaml.safe_load(f)

    raw_str = yaml.dump(raw_config)
    raw_str = raw_str.replace("${HERACLES_AGENTS_PATH}", heracles_path).replace("$HERACLES_AGENTS_PATH", heracles_path)
    config_dict = yaml.safe_load(raw_str)

    experiment = ExperimentDescription(**config_dict)

    results = {}
    for config_name, exp_config in experiment.configurations.items():
        logger.info(f"Running ChatDSG configuration: {config_name}")
        analyzed_questions = exp_config.pipeline.function(exp_config)

        print("\n" + "=" * 60)
        print(f"📊 CHATDSG BENCHMARK RESULTS ({config_name})")
        print("=" * 60)
        display_experiment_results(analyzed_questions)
        results[config_name] = analyzed_questions

    output_dir = Path(__file__).parent / "output"
    output_dir.mkdir(exist_ok=True)
    out_file = output_dir / "chatdsg_natural_pddl_out.yaml"
    
    ae = AnalyzedExperiment(experiment_configurations=results)
    with open(out_file, "w") as f:
        f.write(yaml.dump(ae.model_dump()))

    print(f"\n✅ Results saved to: {out_file}\n")

if __name__ == "__main__":
    main()
