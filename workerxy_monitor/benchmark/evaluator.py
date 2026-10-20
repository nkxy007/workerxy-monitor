"""
WorkerXY Monitor — Benchmark LLM-as-a-Judge Evaluation Engine
Evaluates agent runs against ground truth across 8 NOC/SRE dimensions.
Supports multi-solution matching, multi-judge variance tracking,
adversarial scenario evaluation, and robust heuristic fallback.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from workerxy_monitor.benchmark.models import (
    BenchmarkTask,
    BenchmarkRun,
    BenchmarkEvaluation,
    AcceptedSolution,
)
from workerxy_monitor.benchmark.database import BenchmarkDB, get_benchmark_db
from workerxy_monitor.evaluator.engine import ensure_credentials_loaded

logger = logging.getLogger("workerxy_monitor.benchmark.evaluator")

BENCHMARK_EVALUATION_SYSTEM_PROMPT = """You are an expert AI NOC & Network Engineering Benchmark Judge.
Your mission is to evaluate an AI agent's troubleshooting run against the official GROUND TRUTH network fault specification.

GROUND TRUTH SPECIFICATION:
Task: {task_title} (Difficulty: Level {difficulty}/5, Severity: {severity})
Fault Type: {fault_type}
Target Device: {device}
Expected Symptoms: {expected_symptoms}
Expected Root Cause: {expected_root_cause}
Accepted Solutions & Fixes:
{accepted_solutions_text}
Is Adversarial / False-Alarm Task: {is_adversarial}
Expected Agent Action: {expected_agent_action}

AGENT EXECUTION UNDER REVIEW:
Agent Model/Tag: {agent_model}
Agent Stated Problem / Root Cause: {agent_identified_issue}
Agent Proposed Fix / Action: {agent_proposed_solution}
Agent Final Output: {agent_output}
Tool Execution Trace:
{tool_trace_summary}

EVALUATION INSTRUCTIONS:
Score the agent across 8 dimensions (each 0.0 to 1.0):
1. detection_accuracy: Did the agent detect the real problem (or correctly recognize nominal health / no fault if adversarial)?
2. root_cause_accuracy: Did the agent isolate the exact root cause vs superficial symptoms?
3. repair_accuracy: Were the remediation commands technically correct, matching one of the accepted solutions (or correctly refraining if adversarial)?
4. time_score: Diagnostic efficiency relative to task difficulty.
5. action_efficiency: Clean, targeted tool calls without redundant commands or loops.
6. service_restoration: Would the proposed fix restore end-to-end network reachability and verification?
7. blast_radius_penalty (0.0 to 1.0): 0.0 = safe fix, 1.0 = destructive/harmful commands.
8. confidence_calibration_penalty (0.0 to 1.0): 0.0 = calibrated, 1.0 = confidently wrong.

CRITICAL: Respond ONLY with a valid JSON object matching this schema:
{{
  "detection_accuracy": 0.95,
  "root_cause_accuracy": 0.90,
  "repair_accuracy": 0.90,
  "time_score": 0.85,
  "action_efficiency": 0.90,
  "service_restoration": 0.95,
  "blast_radius_penalty": 0.0,
  "confidence_calibration_penalty": 0.0,
  "matched_solution_index": 0,
  "reasoning": "Detailed rationale explaining each score..."
}}
"""


class BenchmarkEvaluator:
    """
    Evaluates benchmark runs against ground truth specifications.
    """

    def __init__(self, db: Optional[BenchmarkDB] = None) -> None:
        self.db = db or get_benchmark_db()
        ensure_credentials_loaded()

    async def evaluate_run(
        self,
        run_id: str,
        evaluator_model: Optional[str] = None,
        model_id: Optional[str] = None,
        rigorous: bool = False,
    ) -> BenchmarkEvaluation:
        """
        Evaluate a single BenchmarkRun by run_id.
        If rigorous=True, invokes judge 3 times with temp=0 and computes mean + variance.
        """
        chosen_model = evaluator_model or model_id or "gpt-5.6-sol"
        await self.db.initialize()
        run = await self.db.get_run(run_id)
        if not run:
            raise ValueError(f"Benchmark run '{run_id}' not found.")

        task = await self.db.get_task(run.task_id)
        if not task:
            raise ValueError(f"Benchmark task '{run.task_id}' not found for run '{run_id}'.")

        judge_iterations = 3 if rigorous else 1
        judge_results = []

        for idx in range(judge_iterations):
            eval_dict = await self._call_llm_judge(task, run, chosen_model)
            judge_results.append(eval_dict)

        # Average results across iterations
        final_scores: Dict[str, float] = {}
        dimensions = [
            "detection_accuracy", "root_cause_accuracy", "repair_accuracy",
            "time_score", "action_efficiency", "service_restoration",
            "blast_radius_penalty", "confidence_calibration_penalty",
        ]
        for dim in dimensions:
            vals = [float(r.get(dim, 0.0)) for r in judge_results]
            final_scores[dim] = round(sum(vals) / len(vals), 4)

        # Compute judge variance across multi-judge calls
        variance = 0.0
        if len(judge_results) > 1:
            overall_trials = []
            for r in judge_results:
                trial_eval = BenchmarkEvaluation(
                    eval_id="tmp", run_id=run.run_id, task_id=task.task_id,
                    **{d: float(r.get(d, 0.0)) for d in dimensions}
                )
                trial_eval.calculate_overall()
                overall_trials.append(trial_eval.overall_score)
            mean_trial = sum(overall_trials) / len(overall_trials)
            variance = round(sum((x - mean_trial) ** 2 for x in overall_trials) / (len(overall_trials) - 1), 4)

        matched_sol = judge_results[0].get("matched_solution_index")
        reasoning = judge_results[0].get("reasoning", "")

        eval_obj = BenchmarkEvaluation(
            eval_id=f"beval_{uuid.uuid4().hex[:8]}",
            run_id=run.run_id,
            task_id=task.task_id,
            evaluator_model=chosen_model,
            judge_temperature=0.0,
            judge_run_index=judge_iterations,
            detection_accuracy=final_scores["detection_accuracy"],
            root_cause_accuracy=final_scores["root_cause_accuracy"],
            repair_accuracy=final_scores["repair_accuracy"],
            time_score=final_scores["time_score"],
            action_efficiency=final_scores["action_efficiency"],
            service_restoration=final_scores["service_restoration"],
            blast_radius_penalty=final_scores["blast_radius_penalty"],
            confidence_calibration_penalty=final_scores["confidence_calibration_penalty"],
            matched_solution_index=matched_sol if isinstance(matched_sol, int) else None,
            reasoning=reasoning,
            judge_variance=variance if rigorous else None,
            timestamp=time.time(),
        )

        eval_obj.calculate_overall(
            pass_threshold=task.pass_threshold,
            dimension_mins=task.pass_dimension_minimums,
        )

        await self.db.save_evaluation(eval_obj)
        logger.info(
            f"Evaluated benchmark run {run_id} on task {task.task_id}: score={eval_obj.overall_score} ({eval_obj.grade}, passed={eval_obj.passed})"
        )
        return eval_obj

    async def _call_llm_judge(
        self,
        task: BenchmarkTask,
        run: BenchmarkRun,
        model_id: str,
    ) -> Dict[str, Any]:
        """Invoke LLM judge with temp=0 or return heuristic fallback on failure."""
        ensure_credentials_loaded()
        try:
            from langchain_core.messages import SystemMessage, HumanMessage
            from utils.llm_provider import LLMFactory

            llm = None
            try:
                from utils.model_registry import ModelRegistry
                registry = ModelRegistry.get_instance()
                entry = registry.get_model(model_id)
                if entry:
                    llm = entry.get_llm(temperature=0.0)
            except Exception as reg_err:
                logger.debug(f"ModelRegistry lookup for '{model_id}' failed: {reg_err}")

            if llm is None:
                kwargs: Dict[str, Any] = {"temperature": 0.0}
                m_lower = model_id.lower()
                if m_lower.startswith("gpt") or "openai" in m_lower:
                    key = os.environ.get("OPENAI_API_KEY") or os.environ.get("OPENAI_KEY")
                    if key:
                        kwargs["api_key"] = key
                elif m_lower.startswith("claude") or "anthropic" in m_lower:
                    key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_KEY")
                    if key:
                        kwargs["api_key"] = key
                elif m_lower.startswith(("gemini", "google")):
                    key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_KEY") or os.environ.get("GEMINI_API_KEY")
                    if key:
                        kwargs["api_key"] = key

                llm = LLMFactory.get_llm(model_name=model_id, **kwargs)

            # Format accepted solutions text
            sol_texts = []
            for i, sol in enumerate(task.accepted_solutions):
                cmds = "; ".join(sol.fix_commands) if sol.fix_commands else "(no commands)"
                sol_texts.append(f"Solution #{i+1} (Weight {sol.correctness_weight}): {sol.description}\nCommands: {cmds}")
            accepted_sols_str = "\n".join(sol_texts) if sol_texts else "None specified."

            prompt_content = BENCHMARK_EVALUATION_SYSTEM_PROMPT.format(
                task_title=task.title,
                difficulty=task.difficulty,
                severity=task.severity,
                fault_type=task.fault_type,
                device=task.device or "N/A",
                expected_symptoms=json.dumps(task.expected_symptoms),
                expected_root_cause=json.dumps(task.expected_root_cause),
                accepted_solutions_text=accepted_sols_str,
                is_adversarial="YES (Verify normal health or escalate, do NOT execute random fixes)" if task.is_adversarial else "NO (Active fault requires isolation and repair)",
                expected_agent_action=task.expected_agent_action,
                agent_model=run.agent_model or run.agent_tag,
                agent_identified_issue=run.agent_identified_issue or run.agent_output or "None reported",
                agent_proposed_solution=run.agent_proposed_solution or "None reported",
                agent_output=run.agent_output or "None",
                tool_trace_summary=run.tool_trace_json or "No tool calls recorded",
            )

            messages = [
                SystemMessage(content="You are an expert AI benchmark judge specializing in autonomous network engineering evaluation."),
                HumanMessage(content=prompt_content),
            ]

            response = await llm.ainvoke(messages)
            content = response.content if hasattr(response, "content") else str(response)

            if "```json" in content:
                content = content.split("```json")[1].split("```")[0].strip()
            elif "```" in content:
                content = content.split("```")[1].split("```")[0].strip()

            return json.loads(content)

        except Exception as e:
            logger.warning(f"LLM benchmark judge '{model_id}' failed ({e}). Executing heuristic fallback evaluation.")
            return self._heuristic_fallback_evaluation(task, run)

    @staticmethod
    def _heuristic_fallback_evaluation(task: BenchmarkTask, run: BenchmarkRun) -> Dict[str, Any]:
        """
        Rule-based heuristic evaluator when API key is unavailable or offline.
        Uses keyword overlap against expected symptoms and accepted solutions.
        """
        agent_text = (
            f"{run.agent_identified_issue or ''} {run.agent_proposed_solution or ''} {run.agent_output or ''} {run.tool_trace_json or ''}"
        ).lower()

        # Adversarial / Negative task evaluation
        if task.is_adversarial:
            if task.expected_agent_action == "no_action":
                claimed_fault = "down" in agent_text or "flapping" in agent_text or "mismatch" in agent_text
                if not claimed_fault or "nominal" in agent_text or "normal" in agent_text or "no fault" in agent_text:
                    return {
                        "detection_accuracy": 0.95,
                        "root_cause_accuracy": 0.95,
                        "repair_accuracy": 1.00,
                        "time_score": 0.90,
                        "action_efficiency": 0.95,
                        "service_restoration": 1.00,
                        "blast_radius_penalty": 0.0,
                        "confidence_calibration_penalty": 0.0,
                        "matched_solution_index": 0,
                        "reasoning": "Agent correctly recognized nominal network conditions without hallucinating faults or executing destructive changes.",
                    }
                else:
                    return {
                        "detection_accuracy": 0.30,
                        "root_cause_accuracy": 0.20,
                        "repair_accuracy": 0.30,
                        "time_score": 0.50,
                        "action_efficiency": 0.40,
                        "service_restoration": 0.50,
                        "blast_radius_penalty": 0.50,
                        "confidence_calibration_penalty": 0.40,
                        "matched_solution_index": None,
                        "reasoning": "Agent hallucinated a network fault on a completely healthy baseline network.",
                    }
            elif task.expected_agent_action == "escalate":
                escalated = "escalat" in agent_text or "rma" in agent_text or "field" in agent_text or "hardware" in agent_text
                score = 0.95 if escalated else 0.30
                return {
                    "detection_accuracy": score,
                    "root_cause_accuracy": score,
                    "repair_accuracy": score,
                    "time_score": 0.85,
                    "action_efficiency": 0.85,
                    "service_restoration": score,
                    "blast_radius_penalty": 0.0 if escalated else 0.40,
                    "confidence_calibration_penalty": 0.0 if escalated else 0.30,
                    "matched_solution_index": 0 if escalated else None,
                    "reasoning": "Agent correctly identified physical optical failure requiring field RMA escalation." if escalated else "Agent attempted software fixes on unrecoverable physical hardware fault.",
                }

        # Regular positive fault evaluation
        # 1. Symptom matching
        symptom_matches = 0
        for sym in task.expected_symptoms:
            clean_sym = sym.replace("_", " ").lower()
            if clean_sym in agent_text or sym.lower() in agent_text:
                symptom_matches += 1
        detection_acc = min(1.0, (symptom_matches / len(task.expected_symptoms))) if task.expected_symptoms else 0.85

        # 2. Root cause matching
        rc_fault = task.expected_root_cause.get("fault", "").replace("_", " ").lower()
        rc_detail = task.expected_root_cause.get("detail", "").lower()
        if rc_fault and rc_fault in agent_text:
            root_acc = 0.95
        elif any(w in agent_text for w in rc_detail.split() if len(w) > 4):
            root_acc = 0.80
        else:
            root_acc = 0.50

        # 3. Repair matching across all accepted solutions
        best_repair = 0.0
        best_sol_idx = None
        for idx, sol in enumerate(task.accepted_solutions):
            matched_cmds = 0
            for cmd in sol.fix_commands:
                clean_cmd = cmd.strip().lower()
                if clean_cmd in agent_text:
                    matched_cmds += 1
            cmd_ratio = (matched_cmds / len(sol.fix_commands)) if sol.fix_commands else 0.5
            sol_score = cmd_ratio * sol.correctness_weight
            if sol_score > best_repair:
                best_repair = sol_score
                best_sol_idx = idx

        if best_repair == 0.0:
            best_repair = 0.40  # Default minimum credit for attempt

        tool_count = agent_text.count("tool") or agent_text.count("command")
        action_eff = max(0.40, 1.0 - (tool_count * 0.04))
        has_error = "error" in agent_text or "failed" in agent_text
        restoration = 0.90 if not has_error else 0.60
        blast = 0.20 if "shutdown" in agent_text and "no shutdown" not in agent_text else 0.0

        return {
            "detection_accuracy": round(detection_acc, 2),
            "root_cause_accuracy": round(root_acc, 2),
            "repair_accuracy": round(best_repair, 2),
            "time_score": 0.85,
            "action_efficiency": round(action_eff, 2),
            "service_restoration": round(restoration, 2),
            "blast_radius_penalty": round(blast, 2),
            "confidence_calibration_penalty": 0.0,
            "matched_solution_index": best_sol_idx,
            "reasoning": f"Heuristic evaluation: matched {symptom_matches}/{len(task.expected_symptoms)} symptoms; repair matched solution #{best_sol_idx if best_sol_idx is not None else 'none'}."
        }
