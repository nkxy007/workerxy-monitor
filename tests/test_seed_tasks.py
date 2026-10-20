"""
Unit tests validating the 18 seed benchmark tasks and 8 default suites.
"""
from workerxy_monitor.benchmark.seed_tasks import get_seed_tasks, get_default_suites


def test_seed_tasks_count_and_diversity():
    tasks = get_seed_tasks()
    assert len(tasks) == 18, f"Expected exactly 18 seed tasks, found {len(tasks)}"

    task_ids = set()
    diff_counts = {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
    adversarial_count = 0

    for t in tasks:
        # Verify unique IDs
        assert t.task_id not in task_ids, f"Duplicate task_id: {t.task_id}"
        task_ids.add(t.task_id)

        # Verify ground truth fields
        assert t.title, f"Task {t.task_id} missing title"
        assert t.fault_type, f"Task {t.task_id} missing fault_type"
        assert t.difficulty in diff_counts, f"Task {t.task_id} invalid difficulty {t.difficulty}"
        diff_counts[t.difficulty] += 1

        if t.is_adversarial:
            adversarial_count += 1
            assert t.expected_agent_action in ("no_action", "escalate")
        else:
            assert len(t.expected_symptoms) > 0, f"Task {t.task_id} missing symptoms"
            assert len(t.accepted_solutions) > 0, f"Task {t.task_id} missing accepted solutions"

    # Verify all difficulty levels are represented
    for diff, cnt in diff_counts.items():
        assert cnt > 0, f"Difficulty Level {diff} has no tasks!"

    # Verify adversarial tasks count
    assert adversarial_count == 3, f"Expected 3 adversarial tasks, found {adversarial_count}"


def test_default_suites_integrity():
    suites = get_default_suites()
    assert len(suites) == 8, f"Expected 8 default suites, found {len(suites)}"

    tasks = get_seed_tasks()
    valid_task_ids = {t.task_id for t in tasks}

    for s in suites:
        assert s.suite_id, "Suite missing ID"
        assert s.name, "Suite missing name"
        assert len(s.task_ids) > 0, f"Suite {s.suite_id} has empty task list"
        # Verify all referenced tasks exist
        for tid in s.task_ids:
            assert tid in valid_task_ids, f"Suite {s.suite_id} references unknown task '{tid}'"
