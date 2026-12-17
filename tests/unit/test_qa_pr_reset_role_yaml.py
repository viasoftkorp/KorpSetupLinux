from pathlib import Path
import json
import os
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles/qa_pr_reset"
PLAYBOOK = ROOT / "pr-reset-playbook.yml"
TASK_FILES = (
    "main.yml",
    "read_override.yml",
    "reset_compose.yml",
    "reset_sem_imagem_base.yml",
)
CONTROL_KEYS = {
    "name",
    "when",
    "loop",
    "loop_control",
    "register",
    "vars",
    "tags",
    "changed_when",
    "failed_when",
    "delegate_to",
    "become",
}


def load_tasks(filename):
    tasks = yaml.safe_load((ROLE / "tasks" / filename).read_text())
    if not isinstance(tasks, list):
        raise AssertionError(f"{filename} must contain a YAML task list")
    return tasks


def module_tasks(tasks, module):
    return [task for task in tasks if module in task]


def scalar_text(value):
    if isinstance(value, dict):
        return " ".join(
            f"{key} {scalar_text(item)}" for key, item in value.items()
        )
    if isinstance(value, list):
        return " ".join(scalar_text(item) for item in value)
    return str(value)


def module_names(tasks):
    names = set()
    for task in tasks:
        names.update(set(task) - CONTROL_KEYS)
        for block_name in ("block", "rescue", "always"):
            block = task.get(block_name)
            if isinstance(block, list):
                names.update(module_names(block))
    return names


class QaPrResetRoleYamlTests(unittest.TestCase):
    def test_every_required_role_yaml_loads(self):
        for filename in TASK_FILES:
            with self.subTest(filename=filename):
                self.assertIsInstance(load_tasks(filename), list)

    def test_reset_playbook_is_local_privileged_and_role_only(self):
        plays = yaml.safe_load(PLAYBOOK.read_text())
        self.assertEqual(len(plays), 1)
        play = plays[0]

        self.assertEqual(play["hosts"], "127.0.0.1")
        self.assertEqual(play["connection"], "local")
        self.assertIs(play["become"], True)
        self.assertEqual(play["become_user"], "{{ linux_korp.user }}")
        self.assertEqual(
            play["vars"]["ansible_become_password"],
            "{{ linux_korp.password }}",
        )
        self.assertEqual(play["roles"], ["qa_pr_reset"])
        self.assertNotIn("ansible.builtin.import_playbook", play)

        bootstrap_text = (ROOT / "setup.sh").read_text()
        main_text = (ROOT / "main.yml").read_text()
        for filename in ("pr-playbook.yml", "pr-reset-playbook.yml"):
            self.assertNotIn(filename, bootstrap_text)
            self.assertNotIn(filename, main_text)

    def test_main_reads_and_validates_overrides_before_deleting_them(self):
        tasks = load_tasks("main.yml")
        read_index = next(
            index
            for index, task in enumerate(tasks)
            if task.get("ansible.builtin.include_tasks") == "read_override.yml"
        )
        validate_override_index = next(
            (
                index
                for index, task in enumerate(tasks)
                if (
                    "ansible.builtin.set_fact" in task
                    and "qa_pr_index_active_overrides" in scalar_text(task)
                )
            ),
            len(tasks),
        )
        stat_index = next(
            index
            for index, task in enumerate(tasks)
            if "ansible.builtin.stat" in task
        )
        assert_index = next(
            index
            for index, task in enumerate(tasks)
            if "ansible.builtin.assert" in task
            and "qa_pr_reset_base_file.stat.exists" in scalar_text(task)
        )
        compose_check_index = next(
            (
                index
                for index, task in enumerate(tasks)
                if "community.docker.docker_compose_v2" in task
            ),
            len(tasks),
        )
        delete_index = next(
            index
            for index, task in enumerate(tasks)
            if "ansible.builtin.file" in task
        )
        reset_index = next(
            index
            for index, task in enumerate(tasks)
            if task.get("ansible.builtin.include_tasks") == "reset_compose.yml"
        )

        base_assert = tasks[assert_index]["ansible.builtin.assert"]
        base_assert_checks_exists_and_isreg = all(
            expression in base_assert["that"]
            for expression in (
                "qa_pr_reset_base_file.stat.exists | bool",
                "qa_pr_reset_base_file.stat.isreg | bool",
            )
        )
        compose_check_task = (
            tasks[compose_check_index]
            if compose_check_index < len(tasks)
            else {}
        )
        compose_check_module = compose_check_task.get(
            "community.docker.docker_compose_v2", {}
        )

        self.assertLess(read_index, validate_override_index)
        self.assertLess(validate_override_index, stat_index)
        self.assertLess(stat_index, assert_index)
        self.assertLess(assert_index, compose_check_index)
        self.assertLess(compose_check_index, delete_index)
        self.assertLess(delete_index, reset_index)
        self.assertTrue(base_assert_checks_exists_and_isreg)
        self.assertTrue(compose_check_task["check_mode"])
        self.assertEqual(
            compose_check_module["files"],
            ["{{ qa_pr_reset_run.compose_file }}"],
        )

    def test_override_read_builds_unique_base_compose_runs(self):
        tasks = load_tasks("read_override.yml")
        find_tasks = module_tasks(tasks, "ansible.builtin.find")
        slurp_tasks = module_tasks(tasks, "ansible.builtin.slurp")
        override_file_tasks = [
            task
            for task in module_tasks(tasks, "ansible.builtin.set_fact")
            if "qa_pr_reset_override_files" in scalar_text(task)
        ]
        run_tasks = [
            task
            for task in module_tasks(tasks, "ansible.builtin.set_fact")
            if "qa_pr_reset_runs" in scalar_text(task)
        ]

        self.assertEqual(len(find_tasks), 1)
        self.assertEqual(len(slurp_tasks), 1)
        self.assertEqual(len(override_file_tasks), 1)
        self.assertEqual(len(run_tasks), 1)
        self.assertEqual(find_tasks[0]["ansible.builtin.find"]["recurse"], True)
        self.assertNotIn("patterns", find_tasks[0]["ansible.builtin.find"])
        self.assertIn("/pr-overrides", scalar_text(find_tasks[0]))
        self.assertIn(
            "qa_pr_reset_found_overrides.files", scalar_text(slurp_tasks[0])
        )
        self.assertIn("qa_pr_reset_override.path", scalar_text(slurp_tasks[0]))

        override_file_text = scalar_text(override_file_tasks[0])
        self.assertIn("qa_pr_reset_project_src", override_file_text)
        self.assertIn("qa_pr_reset_slurped_override.content", override_file_text)
        self.assertIn("b64decode", override_file_text)
        self.assertIn("from_yaml", override_file_text)

        run_text = scalar_text(run_tasks[0])
        self.assertIn("qa_pr_reset_project_src", run_text)
        self.assertIn("basename", run_text)
        self.assertIn("project_src", run_text)
        self.assertIn("compose_file", run_text)
        self.assertIn(
            "not in qa_pr_reset_runs", scalar_text(run_tasks[0].get("when"))
        )

    def test_main_discovers_and_removes_all_installed_override_roots(self):
        tasks = load_tasks("main.yml")
        discoveries = module_tasks(tasks, "ansible.builtin.find")
        self.assertEqual(len(discoveries), 1)
        discovery = discoveries[0]["ansible.builtin.find"]
        self.assertEqual(discovery["paths"], "{{ compose_dir_path }}")
        self.assertEqual(discovery["patterns"], ["pr-overrides"])
        self.assertEqual(discovery["file_type"], "directory")
        self.assertTrue(discovery["recurse"])

        deletions = module_tasks(tasks, "ansible.builtin.file")
        self.assertEqual(len(deletions), 1)
        deletion = deletions[0]
        args = deletion["ansible.builtin.file"]

        self.assertEqual(args["path"], "{{ qa_pr_reset_override_root }}")
        self.assertEqual(args["state"], "absent")
        self.assertIn("qa_pr_reset_override_roots", scalar_text(deletion["loop"]))
        roots_text = scalar_text(tasks)
        self.assertIn("compose_dir_path", roots_text)
        self.assertIn("qa_pr_reset_found_override_roots.files", roots_text)
        self.assertNotIn("versioned_compose_dir_path", roots_text)
        self.assertGreaterEqual(roots_text.count("regex_replace"), 2)
        self.assertIn("/pr-overrides", roots_text)
        self.assertNotIn("qa_pr_reset_override.path", scalar_text(deletion))

    def test_reset_reapplies_only_each_full_base_compose(self):
        tasks = load_tasks("reset_compose.yml")
        compose_tasks = module_tasks(
            tasks, "community.docker.docker_compose_v2"
        )
        self.assertEqual(len(compose_tasks), 1)
        args = compose_tasks[0]["community.docker.docker_compose_v2"]

        self.assertEqual(
            args["project_src"], "{{ qa_pr_reset_run.project_src }}/"
        )
        self.assertEqual(args["env_files"], ["{{ docker_env_file_path }}"])
        self.assertEqual(args["files"], ["{{ qa_pr_reset_run.compose_file }}"])
        for forbidden in (
            "services",
            "project_name",
            "remove_orphans",
            "pull",
            "recreate",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, args)

    def test_empty_environment_has_no_compose_runs(self):
        main_tasks = load_tasks("main.yml")
        reset_task = next(
            task
            for task in main_tasks
            if task.get("ansible.builtin.include_tasks") == "reset_compose.yml"
        )
        initialization = next(
            task
            for task in main_tasks
            if task.get("ansible.builtin.set_fact", {}).get(
                "qa_pr_reset_runs"
            )
            == []
        )

        self.assertEqual(
            initialization["ansible.builtin.set_fact"]["qa_pr_reset_runs"], []
        )
        self.assertIn("qa_pr_reset_runs", scalar_text(reset_task["loop"]))
        compose_check_tasks = [
            task
            for task in main_tasks
            if "community.docker.docker_compose_v2" in task
        ]
        self.assertEqual(len(compose_check_tasks), 1)
        self.assertIn(
            "qa_pr_reset_runs", scalar_text(compose_check_tasks[0]["loop"])
        )


FAKE_DOCKER = """#!/bin/sh
# docker falso: "image inspect" sempre falha (nada local); "pull"
# responde pelo trecho do nome da imagem.
[ "$1 $2" = "image inspect" ] && exit 1
[ "$1 $2" = "pull -q" ] || exit 127
case "$3" in
  *semimagem*) echo "Error response from daemon: manifest for $3 not found: manifest unknown: manifest unknown" >&2; exit 1 ;;
  *negado*) echo "Error response from daemon: pull access denied for $3, repository does not exist or may require 'docker login'" >&2; exit 1 ;;
  *credencial*) echo "failed to fetch oauth token: 401 Unauthorized" >&2; exit 1 ;;
esac
exit 0
"""

COMPOSE = """services:
  frontend:
    image: korp/app.frontend:2025.1.0.x
  core:
    image: korp/app.semimagem.core:2025.1.0.x
  gateway:
    image: korp/app.semimagem.gateway:2025.1.0.x
"""


class QaPrResetMissingBaseImageTests(unittest.TestCase):
    """Executa de verdade as tarefas de verificação do role, com docker falso."""

    def setUp(self):
        self.ansible_playbook = shutil.which("ansible-playbook")
        self.assertIsNotNone(
            self.ansible_playbook,
            "Ative o ambiente Ansible antes de executar os testes",
        )
        self.temp = Path(tempfile.mkdtemp(prefix="qa-pr-reset-"))
        self.addCleanup(shutil.rmtree, self.temp, True)
        bin_dir = self.temp / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)
        self.src = self.temp / "composes"
        self.src.mkdir()

    def run_checks(self, compose, services):
        (self.src / "app-compose.yml").write_text(compose)
        tasks = load_tasks("main.yml")
        names = [task.get("name") for task in tasks]
        first = names.index("Ler composes base afetados")
        last = names.index("Separar serviços sem imagem base dos demais")
        out = self.temp / "runs.json"
        play = [{
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": {
                "qa_pr_reset_runs": [{
                    "project_src": str(self.src),
                    "compose_file": "app-compose.yml",
                }],
                "qa_pr_reset_active_owners": {
                    f"{self.src}|app-compose.yml|{key}": {}
                    for key in services
                },
            },
            "tasks": tasks[first:last + 1] + [{
                "ansible.builtin.copy": {
                    "dest": str(out),
                    "content": "{{ qa_pr_reset_runs | to_json }}",
                },
            }],
        }]
        playbook = self.temp / "play.yml"
        playbook.write_text(json.dumps(play))
        environment = os.environ.copy()
        environment.pop("ANSIBLE_CONFIG", None)
        environment.update({
            "PATH": f"{self.temp / 'bin'}:{environment['PATH']}",
            "ANSIBLE_FILTER_PLUGINS": str(ROOT / "filter_plugins"),
            "ANSIBLE_LOCALHOST_WARNING": "False",
            "ANSIBLE_NOCOLOR": "1",
        })
        result = subprocess.run(
            [self.ansible_playbook, "-i", "localhost,", str(playbook)],
            cwd=self.temp,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        runs = json.loads(out.read_text()) if out.exists() else None
        return result, runs

    def test_nonexistent_base_image_is_split_and_reset_goes_on(self):
        result, runs = self.run_checks(COMPOSE, ["frontend", "core", "gateway"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [run] = runs
        self.assertEqual(
            [item["service"] for item in run["services_missing"]],
            ["core", "gateway"],
        )
        self.assertEqual(run["services_present"], ["frontend"])

    def test_existing_base_images_keep_the_full_validation(self):
        compose = COMPOSE.replace("semimagem", "ok")
        result, runs = self.run_checks(compose, ["frontend", "core", "gateway"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(runs[0]["services_missing"], [])

    def test_authentication_error_fails_the_reset(self):
        compose = COMPOSE.replace("semimagem", "credencial")
        result, runs = self.run_checks(compose, ["frontend", "core", "gateway"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Não foi possível consultar a imagem base", result.stdout)
        self.assertIn("app.credencial.core", result.stdout)
        self.assertIsNone(runs)

    def test_pull_access_denied_is_ambiguous_and_fails_the_reset(self):
        compose = COMPOSE.replace("semimagem", "negado")
        result, runs = self.run_checks(compose, ["frontend", "core", "gateway"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("app.negado.core", result.stdout)
        self.assertIsNone(runs)

    def test_auth_error_is_not_masked_by_a_missing_image_in_the_same_run(self):
        compose = COMPOSE.replace("korp/app.semimagem.gateway", "korp/app.credencial.gateway")
        result, runs = self.run_checks(compose, ["frontend", "core", "gateway"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(runs)

    def test_reset_removes_missing_services_without_pulling_or_reapplying_them(self):
        main = load_tasks("main.yml")
        validation = next(
            task for task in main
            if "community.docker.docker_compose_v2" in task
        )
        self.assertEqual(
            validation["community.docker.docker_compose_v2"]["services"].count(
                "services_present"
            ),
            1,
        )
        self.assertIn("omit", validation["community.docker.docker_compose_v2"]["services"])
        self.assertIn("services_present | length > 0", validation["when"])

        names = [task.get("name") for task in main]
        self.assertLess(
            names.index("Separar serviços sem imagem base dos demais"),
            names.index("Validar composes base antes de remover overrides"),
        )
        self.assertLess(
            names.index("Impedir reset quando a consulta de imagem base falhou"),
            names.index("Separar serviços sem imagem base dos demais"),
        )

        full = next(
            task for task in main
            if task.get("ansible.builtin.include_tasks") == "reset_compose.yml"
        )
        partial = next(
            task for task in main
            if task.get("ansible.builtin.include_tasks")
            == "reset_sem_imagem_base.yml"
        )
        self.assertIn("services_missing | length == 0", full["when"])
        self.assertIn("services_missing | length > 0", partial["when"])
        self.assertLess(main.index(full), main.index(partial))
        self.assertGreater(
            main.index(full),
            next(
                index for index, task in enumerate(main)
                if "ansible.builtin.file" in task
            ),
        )

        tasks = load_tasks("reset_sem_imagem_base.yml")
        remove, reapply = tasks
        text = scalar_text(remove)
        for expected in ("rm", "--stop", "--force", "services_missing"):
            self.assertIn(expected, text)
        for forbidden in ("down", "--volumes", "--rmi", "--remove-orphans"):
            self.assertNotIn(forbidden, text)
        args = reapply["community.docker.docker_compose_v2"]
        self.assertEqual(args["services"], "{{ qa_pr_reset_run.services_present }}")
        self.assertIn("services_present | length > 0", reapply["when"])
        self.assertNotIn("ansible.builtin.file", module_names(tasks))

    def test_summary_lists_services_removed_without_base_image(self):
        main = load_tasks("main.yml")
        summary = main[-1]
        self.assertIn("ansible.builtin.debug", summary)
        text = scalar_text(summary)
        self.assertIn("Removidos sem imagem base", text)
        self.assertIn("services_missing", text)


if __name__ == "__main__":
    unittest.main()
