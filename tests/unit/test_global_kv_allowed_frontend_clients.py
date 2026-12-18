"""AllowedFrontendClients do KV Global (DEVO-8349).

O setup só acrescentava chaves novas ao KV Global: um ambiente instalado antes do PDV ficava com "Korp.ERP.Frontend" e
o token do Korp.Faturamento.Pdv.Caixa era recusado pelo HasScopeHandler do Viasoft.Core. A lista agora recebe os
clientes de allowed_frontend_clients (group_vars/all) e mantém os cadastrados à mão.
"""
import json
import os
import unittest

import yaml

from _loader import REPO, load, load_module_utils
from test_global_kv_dns_change import ANTIGO, chaves_sobrescritas, endpoints, render_global

FILTRO = load("filter_plugins/korp_global_kv.py", "korp_global_kv").korp_global_allowed_frontend_clients


def obrigatorios():
    with open(os.path.join(REPO, "group_vars/all")) as f:
        return yaml.safe_load(f)["allowed_frontend_clients"]


class FiltroTest(unittest.TestCase):
    def test_acrescenta_o_cliente_que_falta(self):
        self.assertEqual(FILTRO({"AllowedFrontendClients": "Korp.ERP.Frontend"},
                                "Korp.ERP.Frontend,Korp.Faturamento.Pdv.Caixa"),
                         "Korp.ERP.Frontend,Korp.Faturamento.Pdv.Caixa")

    def test_mantem_clientes_cadastrados_a_mao(self):
        self.assertEqual(FILTRO({"AllowedFrontendClients": "Korp.ERP.Frontend, Cliente.Extra"},
                                "Korp.ERP.Frontend,Korp.Faturamento.Pdv.Caixa"),
                         "Korp.ERP.Frontend,Cliente.Extra,Korp.Faturamento.Pdv.Caixa")

    def test_sem_cliente_faltando_devolve_o_valor_atual(self):
        atual = "Korp.Faturamento.Pdv.Caixa , Korp.ERP.Frontend"
        self.assertEqual(FILTRO({"AllowedFrontendClients": atual}, "Korp.ERP.Frontend,Korp.Faturamento.Pdv.Caixa"),
                         atual)

    def test_vazio_ou_ausente(self):
        for kv in ({"AllowedFrontendClients": ""}, {}, None):
            self.assertEqual(FILTRO(kv, "Korp.ERP.Frontend, Korp.Faturamento.Pdv.Caixa"),
                             "Korp.ERP.Frontend,Korp.Faturamento.Pdv.Caixa")

    def test_aceita_lista(self):
        self.assertEqual(FILTRO({"AllowedFrontendClients": "Korp.ERP.Frontend"}, ["Korp.Faturamento.Pdv.Caixa"]),
                         "Korp.ERP.Frontend,Korp.Faturamento.Pdv.Caixa")

    def test_group_vars_tem_o_pdv(self):
        self.assertIn("Korp.Faturamento.Pdv.Caixa", [c.strip() for c in obrigatorios().split(",")])


class GlobalKvTest(unittest.TestCase):
    """Renderiza global.json.j2 e aplica o merge de ensure_kv.yml com as chaves de roles/infrastructure/tasks/main.yml."""

    def setUp(self):
        self.merge = load_module_utils().merge_kv

    def aplica(self, atual):
        novo = render_global(ANTIGO, allowed_frontend_clients=obrigatorios(),
                             korp_global_allowed_frontend_clients=FILTRO(atual, obrigatorios()))
        return self.merge(json.loads(json.dumps(atual)), novo, chaves_sobrescritas())

    def test_chave_e_sobrescrita(self):
        self.assertIn("AllowedFrontendClients", chaves_sobrescritas())

    def test_ambiente_antigo_ganha_o_pdv(self):
        atual = render_global(ANTIGO, allowed_frontend_clients="Korp.ERP.Frontend")
        self.assertEqual(self.aplica(atual)["AllowedFrontendClients"], "Korp.ERP.Frontend,Korp.Faturamento.Pdv.Caixa")

    def test_cliente_cadastrado_a_mao_fica(self):
        atual = render_global(ANTIGO, allowed_frontend_clients="Korp.ERP.Frontend,Cliente.Extra")
        self.assertEqual(self.aplica(atual)["AllowedFrontendClients"],
                         "Korp.ERP.Frontend,Cliente.Extra,Korp.Faturamento.Pdv.Caixa")

    def test_instalacao_nova_usa_o_group_vars(self):
        self.assertEqual(render_global(ANTIGO, allowed_frontend_clients=obrigatorios())["AllowedFrontendClients"],
                         obrigatorios())


class InstallOnlyTest(unittest.TestCase):
    """main.yml: o install-only não roda a role infrastructure e chama a tarefa da lista."""

    def test_install_only_chama_a_tarefa(self):
        with open(os.path.join(REPO, "main.yml")) as f:
            tarefas = yaml.safe_load(f)[0]["tasks"][0]["block"]
        tarefa = next(t for t in tarefas if t.get("name") == "Garantia dos clientes de frontend no kv Global")
        self.assertEqual(tarefa["ansible.builtin.include_role"]["tasks_from"], "consul_kv/allowed_frontend_clients.yml")
        self.assertIn("install-only", tarefa["tags"])
        infra = next(t for t in tarefas if t.get("name") == "Infrastructure")
        self.assertNotIn("install-only", infra["tags"])

    def test_tarefa_grava_so_com_mudanca_e_cas(self):
        with open(os.path.join(REPO, "roles/utils/tasks/consul_kv/allowed_frontend_clients.yml")) as f:
            tarefas = yaml.safe_load(f)
        grava = next(t for t in tarefas if t["name"] == "Garantia dos clientes de frontend no kv Global")
        self.assertIn("cas", grava["community.general.consul_kv"])
        self.assertTrue(any("!=" in c for c in grava["when"]))


if __name__ == "__main__":
    unittest.main()
