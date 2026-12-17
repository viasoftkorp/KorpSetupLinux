import base64
from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import json
import os
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN_PATH = ROOT / "filter_plugins/qa_pr_filters.py"
spec = spec_from_file_location("qa_pr_filters", PLUGIN_PATH)
filters = module_from_spec(spec)
spec.loader.exec_module(filters)


def target(
    pr_key,
    pr,
    service_key,
    project_src="/etc/korp/composes",
    compose_file="logistica-compose.yml",
):
    identity = f"{project_src}|{compose_file}|{service_key}"
    return {
        "target_id": f"{pr_key}|{identity}",
        "identity": identity,
        "pr_key": pr_key,
        "repo": pr_key.rsplit("#", 1)[0],
        "pr": pr,
        "service": service_key,
        "service_key": service_key,
        "desired_image": f"korp/{service_key}:pr{pr}",
        "project_src": project_src,
        "compose_file": compose_file,
        "override_path": f"{project_src}/pr-overrides/pr{pr}/{compose_file}",
    }


class PluginDiscoveryTests(unittest.TestCase):
    def test_root_config_loads_shared_filter_for_ad_hoc_ansible(self):
        ansible_binary = shutil.which("ansible")
        self.assertIsNotNone(
            ansible_binary,
            "Ative o ambiente Ansible antes de executar os testes",
        )
        environment = os.environ.copy()
        environment.pop("ANSIBLE_CONFIG", None)
        environment.pop("ANSIBLE_FILTER_PLUGINS", None)
        environment["ANSIBLE_COLLECTIONS_PATH"] = (
            "/tmp/devo-6789-collections"
        )
        result = subprocess.run(
            [
                ansible_binary,
                "localhost",
                "-i",
                "localhost,",
                "-c",
                "local",
                "-m",
                "ansible.builtin.debug",
                "-a",
                "msg={{ [] | qa_pr_index_active_overrides }}",
            ],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            result.stdout + result.stderr,
        )
        self.assertIn('"msg": {}', result.stdout)


class NormalizePrLinksTests(unittest.TestCase):
    def test_accepts_csv_and_preserves_order(self):
        value = (
            "https://github.com/viasoftkorp/compras/pull/123,"
            " https://github.com/viasoftkorp/vendas/pull/456/"
        )
        self.assertEqual(
            filters.normalize_pr_links(value),
            [
                {
                    "url": "https://github.com/viasoftkorp/compras/pull/123",
                    "repo": "compras",
                    "pr": 123,
                    "key": "compras#123",
                },
                {
                    "url": "https://github.com/viasoftkorp/vendas/pull/456/",
                    "repo": "vendas",
                    "pr": 456,
                    "key": "vendas#456",
                },
            ],
        )

    def test_rejects_unqualified_or_foreign_links(self):
        for value in (
            "123",
            "https://github.com/outra/compras/pull/123",
            "https://bitbucket.org/viasoftkorp/outro/pull-requests/123",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                filters.normalize_pr_links(value)

    def test_accepts_only_the_atualizacao_sistema_bitbucket_link(self):
        value = (
            "https://bitbucket.org/viasoftkorp/korp.atualizacaosistema/"
            "pull-requests/1163"
        )

        self.assertEqual(
            filters.normalize_pr_links(value),
            [{
                "url": value,
                "repo": "korp.atualizacaosistema",
                "pr": 1163,
                "key": "korp.atualizacaosistema#1163",
            }],
        )

    def test_rejects_empty_input(self):
        with self.assertRaises(ValueError):
            filters.normalize_pr_links("")


class MinioParsingTests(unittest.TestCase):
    def test_extracts_only_json_keys_under_expected_prefix(self):
        xml_text = (ROOT / "tests/fixtures/qa_prs/listing.xml").read_text()
        self.assertEqual(
            filters.parse_minio_listing(xml_text, "prs/compras/123/"),
            ["prs/compras/123/korp.compras.core.json"],
        )

    def test_rejects_truncated_listing(self):
        xml_text = """
        <ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
          <IsTruncated>true</IsTruncated>
        </ListBucketResult>
        """
        with self.assertRaises(ValueError):
            filters.parse_minio_listing(xml_text, "prs/compras/123/")

    def test_listing_rejects_nested_json_objects(self):
        xml_text = """
        <ListBucketResult>
          <IsTruncated>false</IsTruncated>
          <Contents><Key>prs/repo-a/123/service.json</Key></Contents>
          <Contents><Key>prs/repo-a/123/nested/other.json</Key></Contents>
        </ListBucketResult>
        """
        self.assertEqual(
            filters.parse_minio_listing(xml_text, "prs/repo-a/123/"),
            ["prs/repo-a/123/service.json"],
        )

class ReportParsingTests(unittest.TestCase):
    def test_validates_container_report_against_object_key(self):
        raw = (ROOT / "tests/fixtures/qa_prs/korp.compras.core.json").read_text()
        report = filters.load_report(
            raw,
            "compras",
            123,
            "prs/compras/123/korp.compras.core.json",
        )
        self.assertEqual(report["desired_image"], "korp/korp.compras.core:2025.1.0.42-pr123")
        self.assertEqual(report["compose_image"], "korp/korp.compras.core")

    def test_accepts_report_that_already_points_to_harbor(self):
        payload = json.loads(
            (ROOT / "tests/fixtures/qa_prs/korp.compras.core.json").read_text()
        )
        payload["imagem"] = "registry-interno.korp.com.br/qa-prs/korp.compras.core"

        report = filters.load_report(
            json.dumps(payload),
            "compras",
            123,
            "prs/compras/123/korp.compras.core.json",
        )

        self.assertEqual(report["compose_image"], "korp/korp.compras.core")
        self.assertEqual(
            report["desired_image"],
            "registry-interno.korp.com.br/qa-prs/korp.compras.core:"
            "2025.1.0.42-pr123",
        )

    def test_rejects_kind_not_implemented_in_phase_one(self):
        raw = json.dumps({
            "kind": "delphi",
            "pr": 123,
            "repositorio": "compras",
            "branch": "DEVO-6789-delphi",
            "servico": "KorpCadastrosService",
            "imagem": "korp/KorpCadastrosService",
            "tag": "2025.1.0.42-pr123",
            "versao": "2025.1.0",
            "commit": "abc1234",
            "build": 42,
        })
        with self.assertRaises(ValueError):
            filters.load_report(
                raw,
                "compras",
                123,
                "prs/compras/123/KorpCadastrosService.json",
            )

    def test_loads_atualizacao_sistema_manifest_from_its_canonical_prefix(self):
        raw = json.dumps({
            "kind": "container",
            "pr": 1163,
            "repositorio": "korp.atualizacaosistema",
            "branch": "bugfix/SD-40163-m",
            "servico": "korp.atualizacaosistema",
            "imagem": (
                "registry-interno.korp.com.br/qa-prs/korp.atualizacaosistema"
            ),
            "tag": "1.0.3-pr1163",
            "versao": "1.0",
            "commit": "1b9044ca180c57fd643a15e65dc7e48a7dea829a",
            "build": 3,
        })

        report = filters.load_report(
            raw,
            "korp.atualizacaosistema",
            1163,
            (
                "prs/korp.atualizacaosistema/1163/"
                "korp.atualizacaosistema.json"
            ),
        )

        self.assertEqual(
            "korp/korp.atualizacaosistema",
            report["compose_image"],
        )
        self.assertEqual(
            "registry-interno.korp.com.br/qa-prs/korp.atualizacaosistema:"
            "1.0.3-pr1163",
            report["desired_image"],
        )


class RegistryResolutionTests(unittest.TestCase):
    def setUp(self):
        raw = (ROOT / "tests/fixtures/qa_prs/korp.compras.core.json").read_text()
        self.report = filters.load_report(
            raw,
            "compras",
            123,
            "prs/compras/123/korp.compras.core.json",
        )

    def test_prefers_harbor_when_artifact_exists(self):
        harbor_report = dict(self.report)
        harbor_report["imagem"] = "registry-interno.korp.com.br/qa-prs/korp.compras.core"
        resolved = filters.resolve_registry_image(
            harbor_report,
            200,
            "registry-interno.korp.com.br",
            "qa-prs",
        )

        self.assertEqual(
            resolved["desired_image"],
            "registry-interno.korp.com.br/qa-prs/korp.compras.core:"
            "2025.1.0.42-pr123",
        )
        self.assertEqual(resolved["image_registry"], "harbor")

    def test_falls_back_to_report_image_only_when_harbor_returns_404(self):
        resolved = filters.resolve_registry_image(
            self.report,
            404,
            "registry-interno.korp.com.br",
            "qa-prs",
        )

        self.assertEqual(
            resolved["desired_image"],
            "korp/korp.compras.core:2025.1.0.42-pr123",
        )
        self.assertEqual(resolved["image_registry"], "dockerhub")

        with self.assertRaises(ValueError):
            filters.resolve_registry_image(
                self.report,
                503,
                "registry-interno.korp.com.br",
                "qa-prs",
            )

    def test_does_not_fallback_when_new_report_points_to_missing_harbor_tag(self):
        harbor_report = dict(self.report)
        harbor_report["imagem"] = "registry-interno.korp.com.br/qa-prs/korp.compras.core"

        with self.assertRaisesRegex(ValueError, "declara Harbor"):
            filters.resolve_registry_image(
                harbor_report,
                404,
                "registry-interno.korp.com.br",
                "qa-prs",
            )


class ReportVersionTests(unittest.TestCase):
    def test_selects_the_single_report_version(self):
        reports = [
            {"versao": "2025.1.0"},
            {"versao": "2025.1.0"},
        ]

        self.assertEqual(
            "2025.1.0",
            filters.select_report_version(reports),
        )

    def test_rejects_reports_from_different_versions(self):
        reports = [
            {"versao": "2024.2.0"},
            {"versao": "2025.1.0"},
        ]

        with self.assertRaisesRegex(ValueError, "versões diferentes"):
            filters.select_report_version(reports)

    def test_rejects_unsafe_or_missing_version(self):
        for reports in ([], [{"versao": "../2025.1.0"}], [{}]):
            with self.subTest(reports=reports):
                with self.assertRaises(ValueError):
                    filters.select_report_version(reports)

    def test_ignores_unversioned_atualizacao_sistema(self):
        reports = [
            {
                "servico": "korp.atualizacaosistema",
                "versao": "1.0",
            },
            {
                "servico": "korp.compras.core",
                "versao": "2025.1.0",
            },
        ]

        self.assertEqual(
            "2025.1.0",
            filters.select_report_version(
                reports,
                ["korp.atualizacaosistema"],
            ),
        )

    def test_uses_only_generic_compose_when_all_services_are_unversioned(self):
        reports = [{
            "servico": "korp.atualizacaosistema",
            "versao": "1.0",
        }]

        self.assertIsNone(
            filters.select_report_version(
                reports,
                ["korp.atualizacaosistema"],
            )
        )


class BuildTargetsTests(unittest.TestCase):
    def test_finds_service_by_image_and_keeps_yaml_service_key(self):
        reports = [{
            "pr_key": "compras#123",
            "repositorio": "compras",
            "pr": 123,
            "servico": "korp.compras.core",
            "imagem": "registry-interno.korp.com.br/qa-prs/korp.compras.core",
            "compose_image": "korp/korp.compras.core",
            "tag": "2025.1.0.42-pr123",
            "desired_image": "registry-interno.korp.com.br/qa-prs/korp.compras.core:2025.1.0.42-pr123",
        }]
        compose_files = [{
            "path": "/etc/korp/composes/compras-compose.yml",
            "content": {
                "services": {
                    "korp-compras-core": {
                        "image": "korp/korp.compras.core:2025.1.0.x"
                    }
                }
            },
        }]
        targets = filters.build_targets(reports, compose_files)
        self.assertEqual(targets[0]["service_key"], "korp-compras-core")
        self.assertEqual(targets[0]["project_src"], "/etc/korp/composes")
        self.assertEqual(
            targets[0]["override_path"],
            "/etc/korp/composes/pr-overrides/pr123/compras-compose.yml",
        )

    def test_rejects_service_not_found_or_duplicated(self):
        report = {
            "pr_key": "compras#123",
            "repositorio": "compras",
            "pr": 123,
            "servico": "korp.compras.core",
            "imagem": "korp/korp.compras.core",
            "tag": "2025.1.0.42-pr123",
            "desired_image": "korp/korp.compras.core:2025.1.0.42-pr123",
        }
        with self.assertRaises(ValueError):
            filters.build_targets([report], [])
        duplicate = [
            {"path": f"/tmp/{name}-compose.yml",
             "content": {"services": {"core": {"image": "korp/korp.compras.core:base"}}}}
            for name in ("a", "b")
        ]
        with self.assertRaises(ValueError):
            filters.build_targets([report], duplicate)


class ConflictPlanningTests(unittest.TestCase):
    def setUp(self):
        self.current = target(
            pr_key="logistica#579", pr=579, service_key="wms-core"
        )
        self.incoming = target(
            pr_key="logistica#580", pr=580, service_key="wms-core"
        )
        self.other_service = target(
            pr_key="logistica#580", pr=580, service_key="wms-gateway"
        )
        self.active = {
            self.current["identity"]: {
                "pr_key": "logistica#579",
                "pr": 579,
                "override_path": self.current["override_path"],
                "service_key": "wms-core",
            }
        }

    def test_different_service_in_same_compose_is_not_a_conflict(self):
        plan = filters.resolve_application(
            [self.other_service], self.active, policy="fail"
        )
        self.assertEqual(plan["conflicts"], [])
        self.assertEqual(plan["apply_targets"], [self.other_service])

    def test_reapplying_same_pr_is_not_a_conflict(self):
        plan = filters.resolve_application(
            [self.current], self.active, policy="fail"
        )
        self.assertEqual(plan["conflicts"], [])

    def test_same_number_from_different_repositories_conflicts(self):
        current = target("repo-a#123", 123, "wms-core")
        incoming = target("repo-b#123", 123, "wms-core")
        conflicts = filters.detect_conflicts([current, incoming], {})
        self.assertEqual(
            [conflict["target_id"] for conflict in conflicts],
            [incoming["target_id"]],
        )

    def test_repo_qualified_refresh_does_not_conflict(self):
        incoming = target("repo-a#123", 123, "wms-core")
        owner = {**incoming, "pr_key": "repo-a#123"}
        self.assertEqual(
            filters.detect_conflicts(
                [incoming], {incoming["identity"]: owner}
            ),
            [],
        )

    def test_legacy_numeric_owner_conflicts_conservatively(self):
        incoming = target("repo-a#123", 123, "wms-core")
        owner = {**incoming, "pr_key": "#123"}
        self.assertEqual(
            len(filters.detect_conflicts(
                [incoming], {incoming["identity"]: owner}
            )),
            1,
        )

    def test_fail_and_abort_produce_no_mutations(self):
        for policy, decisions in (
            ("fail", {}),
            ("ask", {self.incoming["target_id"]: "abort"}),
        ):
            plan = filters.resolve_application(
                [self.incoming], self.active, policy=policy, decisions=decisions
            )
            self.assertFalse(plan["may_mutate"])
            self.assertEqual(plan["writes"], [])
            self.assertEqual(plan["deletes"], [])

    def test_keep_skips_only_conflicting_target(self):
        plan = filters.resolve_application(
            [self.incoming, self.other_service], self.active, policy="keep"
        )
        self.assertEqual(plan["skipped_targets"], [self.incoming])
        self.assertEqual(plan["apply_targets"], [self.other_service])

    def test_replace_removes_old_owner_and_applies_new_target(self):
        plan = filters.resolve_application(
            [self.incoming], self.active, policy="replace"
        )
        self.assertEqual(
            plan["remove_services"],
            [{
                "path": self.current["override_path"],
                "service_key": "wms-core",
            }],
        )
        self.assertEqual(plan["apply_targets"], [self.incoming])

    def test_two_argument_detection_uses_keep_at_collisions(self):
        conflicts = filters.detect_conflicts(
            [self.incoming, self.current], self.active
        )
        self.assertEqual(
            [conflict["target_id"] for conflict in conflicts],
            [self.incoming["target_id"]],
        )

    def test_explicit_empty_decisions_stops_at_first_unresolved_conflict(self):
        later = target("logistica#581", 581, "wms-core")
        conflicts = filters.detect_conflicts(
            [self.incoming, later], self.active, {}
        )
        self.assertEqual(
            [conflict["target_id"] for conflict in conflicts],
            [self.incoming["target_id"]],
        )

    def test_explicit_keep_preserves_owner_for_following_refresh(self):
        conflicts = filters.detect_conflicts(
            [self.incoming, self.current],
            self.active,
            {self.incoming["target_id"]: "keep"},
        )
        self.assertEqual(
            [conflict["target_id"] for conflict in conflicts],
            [self.incoming["target_id"]],
        )

    def test_explicit_replace_reveals_next_real_conflict(self):
        conflicts = filters.detect_conflicts(
            [self.incoming, self.current],
            self.active,
            {self.incoming["target_id"]: "replace"},
        )
        self.assertEqual(
            [conflict["target_id"] for conflict in conflicts],
            [self.incoming["target_id"], self.current["target_id"]],
        )
        self.assertEqual(conflicts[1]["current"], self.incoming)

    def test_plan_conflicts_follow_ask_replay(self):
        keep_plan = filters.resolve_application(
            [self.incoming, self.current],
            self.active,
            policy="ask",
            decisions={self.incoming["target_id"]: "keep"},
        )
        replace_plan = filters.resolve_application(
            [self.incoming, self.current],
            self.active,
            policy="ask",
            decisions={
                self.incoming["target_id"]: "replace",
                self.current["target_id"]: "keep",
            },
        )
        self.assertEqual(
            [conflict["target_id"] for conflict in keep_plan["conflicts"]],
            [self.incoming["target_id"]],
        )
        self.assertEqual(
            [conflict["target_id"] for conflict in replace_plan["conflicts"]],
            [self.incoming["target_id"], self.current["target_id"]],
        )


class MutationShapeTests(unittest.TestCase):
    def setUp(self):
        self.old_path = (
            "/etc/korp/composes/pr-overrides/pr579/logistica-compose.yml"
        )
        self.current_content = {
            "services": {
                "wms-core": {
                    "image": "korp/wms-core:pr579",
                    "labels": {"korp.pr": "579"},
                },
                "wms-gateway": {
                    "image": "korp/wms-gateway:pr579",
                    "labels": {"korp.pr": "579"},
                },
            }
        }

    def active_owners(self, content=None):
        override_file = {
            "project_src": "/etc/korp/composes",
            "path": self.old_path,
            "content": content or self.current_content,
        }
        return filters.index_active_overrides([override_file]), override_file

    def test_indexes_each_active_service_without_aliasing_input(self):
        active, override_file = self.active_owners()
        core_identity = "/etc/korp/composes|logistica-compose.yml|wms-core"
        self.assertEqual(active[core_identity]["pr_key"], "#579")
        self.assertEqual(active[core_identity]["pr"], 579)
        self.assertEqual(active[core_identity]["override_path"], self.old_path)
        self.assertEqual(active[core_identity]["service_key"], "wms-core")
        self.assertIsNot(
            active[core_identity]["override_content"], override_file["content"]
        )

    def test_indexes_repo_qualified_owner(self):
        content = deepcopy(self.current_content)
        content["services"]["wms-core"]["labels"]["korp.repositorio"] = (
            "logistica"
        )
        active, _ = self.active_owners(content)
        identity = "/etc/korp/composes|logistica-compose.yml|wms-core"
        self.assertEqual(active[identity]["pr_key"], "logistica#579")

    def test_indexes_valid_legacy_owner_without_repository_label(self):
        active = filters.index_active_overrides([{
            "project_src": "/srv",
            "path": "/srv/pr-overrides/pr123/app-compose.yml",
            "content": {
                "services": {
                    "api": {
                        "image": "korp/api:pr123",
                        "labels": {"korp.pr": "123"},
                    }
                }
            },
        }])
        identity = "/srv|app-compose.yml|api"
        self.assertEqual(active[identity]["pr_key"], "#123")

    def test_rejects_service_without_pr_label(self):
        content = deepcopy(self.current_content)
        del content["services"]["wms-core"]["labels"]["korp.pr"]
        with self.assertRaisesRegex(ValueError, "Label korp.pr inválida"):
            self.active_owners(content)

    def test_rejects_repeated_override_root_for_expected_project(self):
        override_file = {
            "project_src": "/srv",
            "path": (
                "/srv/pr-overrides/pr1/pr-overrides/"
                "pr123/app-compose.yml"
            ),
            "content": {
                "services": {
                    "api": {
                        "image": "korp/api:pr123",
                        "labels": {"korp.pr": "123"},
                    }
                }
            },
        }
        with self.assertRaisesRegex(ValueError, "Caminho de override inválido"):
            filters.index_active_overrides([override_file])

    def test_rejects_missing_or_mismatched_project_src(self):
        content = {
            "services": {
                "api": {
                    "image": "korp/api:pr123",
                    "labels": {"korp.pr": "123"},
                }
            }
        }
        invalid_overrides = [
            {
                "path": "/srv/pr-overrides/pr123/app-compose.yml",
                "content": content,
            },
            {
                "project_src": "/srv/other",
                "path": "/srv/pr-overrides/pr123/app-compose.yml",
                "content": content,
            },
        ]
        for override_file in invalid_overrides:
            with self.subTest(override_file=override_file):
                with self.assertRaises(ValueError):
                    filters.index_active_overrides([override_file])

    def test_rejects_invalid_override_schema(self):
        invalid_overrides = [
            {
                "project_src": "/srv",
                "path": "/srv/pr-overrides/pr123/app-compose.yml",
                "content": [],
            },
            {
                "project_src": "/srv",
                "path": "/srv/pr-overrides/pr123/app-compose.yml",
                "content": {"services": {}},
            },
            {
                "project_src": "/srv",
                "path": "/srv/pr-overrides/pr123/app-compose.yml",
                "content": {
                    "services": {
                        "api": {"labels": {"korp.pr": "123"}}
                    }
                },
            },
            {
                "project_src": "/srv",
                "path": (
                    "/srv/pr-overrides/pr123/nested/app-compose.yml"
                ),
                "content": {
                    "services": {
                        "api": {
                            "image": "korp/api:pr123",
                            "labels": {"korp.pr": "123"},
                        }
                    }
                },
            },
        ]
        for override_file in invalid_overrides:
            with self.subTest(override_file=override_file):
                with self.assertRaises(ValueError):
                    filters.index_active_overrides([override_file])

    def test_rejects_invalid_repository_label(self):
        content = deepcopy(self.current_content)
        content["services"]["wms-core"]["labels"]["korp.repositorio"] = (
            "repo/invalido"
        )
        with self.assertRaisesRegex(
            ValueError, "Label korp.repositorio inválida"
        ):
            self.active_owners(content)

    def test_rejects_duplicate_persisted_owner_identity(self):
        override_files = [
            {
                "project_src": "/etc/korp/composes",
                "path": (
                    f"/etc/korp/composes/pr-overrides/pr{pr}/"
                    "logistica-compose.yml"
                ),
                "content": {
                    "services": {
                        "wms-core": {
                            "image": f"korp/wms-core:pr{pr}",
                            "labels": {"korp.pr": str(pr)},
                        }
                    }
                },
            }
            for pr in (579, 580)
        ]
        with self.assertRaisesRegex(ValueError, "Mais de um override ativo"):
            filters.index_active_overrides(override_files)

    def test_rejects_noncanonical_override_paths(self):
        paths = (
            "/etc/korp/composes/pr-overrides/logistica-compose.yml",
            "/etc/korp/composes/pr-overrides/pr0/logistica-compose.yml",
            "/etc/korp/composes/pr-overrides/pr579/nested/logistica-compose.yml",
            "/etc/korp/composes/pr-overrides/pr579/logistica.yml",
        )
        for path in paths:
            with self.subTest(path=path), self.assertRaisesRegex(
                ValueError, "Caminho de override inválido"
            ):
                filters.index_active_overrides([{
                    "project_src": "/etc/korp/composes",
                    "path": path,
                    "content": self.current_content,
                }])

    def test_rejects_nonpositive_pr_label(self):
        override_file = {
            "project_src": "/etc/korp/composes",
            "path": "/etc/korp/composes/pr-overrides/pr1/logistica-compose.yml",
            "content": {
                "services": {
                    "wms-core": {
                        "image": "korp/wms-core:pr1",
                        "labels": {"korp.pr": "0"},
                    }
                }
            },
        }
        with self.assertRaisesRegex(ValueError, "Label korp.pr inválida"):
            filters.index_active_overrides([override_file])

    def test_rejects_override_path_pr_different_from_label(self):
        override_file = {
            "project_src": "/etc/korp/composes",
            "path": "/etc/korp/composes/pr-overrides/pr580/logistica-compose.yml",
            "content": {
                "services": {
                    "wms-core": {
                        "image": "korp/wms-core:pr579",
                        "labels": {"korp.pr": "579"},
                    }
                }
            },
        }
        with self.assertRaisesRegex(ValueError, "PR do caminho diverge"):
            filters.index_active_overrides([override_file])

    def test_replace_of_only_service_deletes_old_override(self):
        current_content = {
            "services": {
                "wms-core": {
                    "image": "korp/wms-core:pr579",
                    "labels": {"korp.pr": "579"},
                }
            }
        }
        active, override_file = self.active_owners(current_content)
        incoming = target("logistica#580", 580, "wms-core")
        plan = filters.resolve_application([incoming], active, policy="replace")
        self.assertEqual(plan["deletes"], [self.old_path])
        self.assertEqual(
            plan["writes"],
            [{
                "path": incoming["override_path"],
                "content": {
                    "services": {
                        "wms-core": {
                            "image": "korp/wms-core:pr580",
                            "labels": {
                                "korp.pr": "580",
                                "korp.repositorio": "logistica",
                            },
                        }
                    }
                },
            }],
        )
        self.assertEqual(override_file["content"], current_content)

    def test_replace_rewrites_old_override_when_another_service_remains(self):
        active, override_file = self.active_owners()
        incoming = target("logistica#580", 580, "wms-core")
        plan = filters.resolve_application([incoming], active, policy="replace")
        writes = {write["path"]: write["content"] for write in plan["writes"]}
        self.assertEqual(plan["deletes"], [])
        self.assertEqual(
            writes[self.old_path],
            {"services": {"wms-gateway": self.current_content["services"]["wms-gateway"]}},
        )
        self.assertEqual(override_file["content"], self.current_content)

    def test_groups_two_services_in_one_write_and_compose_run(self):
        incoming = [
            target("logistica#580", 580, "wms-core"),
            target("logistica#580", 580, "wms-gateway"),
        ]
        plan = filters.resolve_application(incoming, {}, policy="fail")
        self.assertEqual(
            plan["writes"],
            [{
                "path": incoming[0]["override_path"],
                "content": {
                    "services": {
                        "wms-core": {
                            "image": "korp/wms-core:pr580",
                            "labels": {
                                "korp.pr": "580",
                                "korp.repositorio": "logistica",
                            },
                        },
                        "wms-gateway": {
                            "image": "korp/wms-gateway:pr580",
                            "labels": {
                                "korp.pr": "580",
                                "korp.repositorio": "logistica",
                            },
                        },
                    }
                },
            }],
        )
        self.assertEqual(
            plan["compose_runs"],
            [{
                "project_src": "/etc/korp/composes",
                "files": [
                    "logistica-compose.yml",
                    "pr-overrides/pr580/logistica-compose.yml",
                ],
                "services": ["wms-core", "wms-gateway"],
            }],
        )

    def test_keep_does_not_advance_simulated_owner(self):
        active, _ = self.active_owners()
        first = target("logistica#580", 580, "wms-core")
        kept = target("logistica#581", 581, "wms-core")
        plan = filters.resolve_application(
            [first, kept],
            active,
            policy="ask",
            decisions={first["target_id"]: "replace", kept["target_id"]: "keep"},
        )
        self.assertEqual(plan["apply_targets"], [first])
        self.assertEqual(plan["skipped_targets"], [kept])
        write_paths = [write["path"] for write in plan["writes"]]
        self.assertIn(first["override_path"], write_paths)
        self.assertNotIn(kept["override_path"], write_paths)

    def test_replaced_batch_candidate_never_produces_a_write(self):
        first = target("logistica#580", 580, "wms-core")
        final = target("logistica#581", 581, "wms-core")
        plan = filters.resolve_application([first, final], {}, policy="replace")
        self.assertEqual(plan["apply_targets"], [final])
        self.assertEqual(
            [write["path"] for write in plan["writes"]],
            [final["override_path"]],
        )

    def test_refresh_then_replace_removes_persisted_owner(self):
        current_content = {
            "services": {
                "wms-core": {
                    "image": "korp/wms-core:pr579",
                    "labels": {"korp.pr": "579"},
                }
            }
        }
        active, _ = self.active_owners(current_content)
        refresh = target("logistica#579", 579, "wms-core")
        final = target("logistica#580", 580, "wms-core")
        plan = filters.resolve_application([refresh, final], active, policy="replace")
        self.assertEqual(plan["apply_targets"], [final])
        self.assertEqual(plan["deletes"], [self.old_path])
        self.assertEqual(
            [write["path"] for write in plan["writes"]],
            [final["override_path"]],
        )

    def test_invalid_or_missing_ask_decision_aborts(self):
        active, _ = self.active_owners()
        incoming = target("logistica#580", 580, "wms-core")
        for decisions in ({}, {incoming["target_id"]: "invalid"}):
            with self.subTest(decisions=decisions):
                plan = filters.resolve_application(
                    [incoming], active, policy="ask", decisions=decisions
                )
                self.assertFalse(plan["may_mutate"])
                self.assertEqual(plan["compose_runs"], [])

    def test_rejects_unknown_policy(self):
        with self.assertRaisesRegex(ValueError, "Política de conflito inválida"):
            filters.resolve_application([], {}, policy="unknown")


def base_slurp(compose_file, text, project_src="/etc/korp/composes"):
    return {
        "content": base64.b64encode(text.encode()).decode(),
        "qa_pr_reset_run": {
            "project_src": project_src,
            "compose_file": compose_file,
        },
    }


COMISSAO_COMPOSE = """
services:
  comissao-frontend:
    image: korp/korp.vendas.comissao-frontend:2025.1.0.x
  comissao-core:
    image: korp/korp.vendas.comissao.core:2025.1.0.x
  comissao-gateway:
    image: korp/korp.vendas.comissao.gateway:2025.1.0.x
  sem-override:
    image: korp/korp.outro:2025.1.0.x
"""


def owners(compose_file, *service_keys, project_src="/etc/korp/composes"):
    return {
        f"{project_src}|{compose_file}|{key}": {} for key in service_keys
    }


class ResetImageClassificationTests(unittest.TestCase):
    def classify(self, rc, stderr=""):
        checks = filters.classify_image_checks(
            [{"qa_pr_reset_image": "korp/x:1", "rc": rc, "stderr": stderr}]
        )
        return checks["korp/x:1"]["status"]

    def test_existing_image_is_exists(self):
        self.assertEqual(self.classify(0), "exists")

    def test_nonexistent_image_is_missing(self):
        for stderr in (
            "Error response from daemon: manifest for korp/x:1 not found: "
            "manifest unknown: manifest unknown",
            "manifest unknown: manifest unknown",
            "manifest for korp/x:1 not found: manifest unknown",
            "errors:\nname unknown: repository name not known to registry",
        ):
            with self.subTest(stderr=stderr):
                self.assertEqual(self.classify(1, stderr), "missing")

    def test_credential_network_and_other_errors_are_not_missing(self):
        for stderr in (
            "failed to fetch oauth token: 401 Unauthorized",
            "unauthorized: authentication required",
            "pull access denied for korp/x, repository does not exist or "
            "may require 'docker login': denied",
            "denied: requested access to the resource is denied",
            "Get https://registry-1.docker.io/v2/: dial tcp: i/o timeout",
            "dial tcp: lookup registry-1.docker.io: no such host",
            "x509: certificate signed by unknown authority",
            "sh: 1: docker: not found",
            "manifest unknown ... 401 Unauthorized",
            "Error response from daemon: pull access denied for korp/x, "
            "repository does not exist or may require 'docker login'",
            "no such manifest: docker.io/korp/x:1",
            "",
        ):
            with self.subTest(stderr=stderr):
                self.assertEqual(self.classify(1, stderr), "error")
        self.assertEqual(self.classify(125, "docker: executable file not found"), "error")

    def test_error_detail_keeps_only_first_line_truncated(self):
        checks = filters.classify_image_checks(
            [{"qa_pr_reset_image": "i", "rc": 1, "stderr": "401 Unauthorized\nsegunda " + "x" * 500}]
        )
        self.assertEqual(checks["i"]["detail"], "401 Unauthorized")


class ResetPlanTests(unittest.TestCase):
    def test_base_images_cover_only_services_with_override(self):
        images = filters.reset_base_images(
            [base_slurp("VEN17_W-compose.yml", COMISSAO_COMPOSE)],
            owners("VEN17_W-compose.yml", "comissao-core", "comissao-gateway"),
        )
        self.assertEqual(
            images,
            [
                "korp/korp.vendas.comissao.core:2025.1.0.x",
                "korp/korp.vendas.comissao.gateway:2025.1.0.x",
            ],
        )

    def test_base_images_skip_unresolved_variables(self):
        images = filters.reset_base_images(
            [base_slurp("a-compose.yml", "services:\n  a:\n    image: korp/a:${TAG}\n")],
            owners("a-compose.yml", "a"),
        )
        self.assertEqual(images, [])

    def test_missing_services_are_split_from_the_rest(self):
        checks = {
            "korp/korp.vendas.comissao.core:2025.1.0.x": {"status": "missing"},
            "korp/korp.vendas.comissao.gateway:2025.1.0.x": {"status": "missing"},
            "korp/korp.vendas.comissao-frontend:2025.1.0.x": {"status": "exists"},
        }
        [run] = filters.reset_plan(
            [base_slurp("VEN17_W-compose.yml", COMISSAO_COMPOSE)],
            owners(
                "VEN17_W-compose.yml",
                "comissao-frontend", "comissao-core", "comissao-gateway",
            ),
            checks,
        )
        self.assertEqual(
            [item["service"] for item in run["services_missing"]],
            ["comissao-core", "comissao-gateway"],
        )
        self.assertEqual(
            run["services_present"], ["comissao-frontend", "sem-override"]
        )
        self.assertEqual(run["compose_file"], "VEN17_W-compose.yml")
        self.assertIn("comissao-core", run["services_missing"][0]["label"])

    def test_missing_image_without_override_is_not_dropped(self):
        checks = {"korp/korp.outro:2025.1.0.x": {"status": "missing"}}
        [run] = filters.reset_plan(
            [base_slurp("VEN17_W-compose.yml", COMISSAO_COMPOSE)],
            owners("VEN17_W-compose.yml", "comissao-core"),
            checks,
        )
        self.assertEqual(run["services_missing"], [])
        self.assertIn("sem-override", run["services_present"])


if __name__ == "__main__":
    unittest.main()
