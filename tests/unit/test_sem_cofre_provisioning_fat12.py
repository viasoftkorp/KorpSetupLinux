"""O que a atualização com sem_cofre=true deixa de fazer por depender de segredos do cofre.

- salt-minion e zabbix-agent2: o cadastro e o nome visível passam pelo vault manager, e a PSK do Zabbix vem do cofre;
  a configuração atual dos dois fica como está.
- FAT12: o KV do Viasoft.Billing.CTE.SEFAZ sobrescreve a chave ACBr; sem o cofre ela seria trocada pela sentinela.
- Clientes OAuth Octopus.APS e Viasoft.IntegracaoPropostaComercialWeb: o segredo vem do cofre; o SQL só cria o cliente
  se ele não existe, então pular não muda instalação nenhuma, e evita criar um cliente com a sentinela como segredo.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

import jinja2
import yaml

from _loader import REPO


def carregar(relpath):
    with open(os.path.join(REPO, relpath)) as f:
        return yaml.safe_load(f)


def avaliar(when, **variaveis):
    env = jinja2.Environment()
    env.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("true", "1", "yes")
    condicoes = when if isinstance(when, list) else [when]
    return all(env.compile_expression(str(c))(**variaveis) for c in condicoes)


class PuladosComAFlagTest(unittest.TestCase):
    def conferir(self, tarefa):
        self.assertIn("when", tarefa, tarefa.get("name"))
        self.assertFalse(avaliar(tarefa["when"], korp_sem_cofre=True))
        self.assertTrue(avaliar(tarefa["when"], korp_sem_cofre=False))
        self.assertTrue(avaliar(tarefa["when"]))

    def test_salt_e_zabbix(self):
        tarefas = carregar("roles/provisioning/tasks/main.yml")
        for arquivo in ("salt_minion_setup.yml", "zabbix_setup.yml"):
            with self.subTest(arquivo):
                self.conferir(next(t for t in tarefas if t.get("import_tasks") == arquivo))

    def test_clientes_oauth_custom(self):
        for relpath, cliente in (("roles/APS/tasks/main.yml", "Octopus.APS"),
                                 ("roles/infrastructure-desktop/tasks/main.yml",
                                  "Viasoft.IntegracaoPropostaComercialWeb")):
            with self.subTest(cliente):
                tarefa = next(t for t in carregar(relpath)
                              if t.get("vars", {}).get("service_name") == cliente
                              and "CustomOauthClients" in str(t.get("vars", {}).get("secret")))
                self.conferir(tarefa)

    def test_escopos_do_octopus_aps(self):
        # sem o cliente (pulado acima), o add_oauth_scope.sql inseriria o escopo com ClientId NULL e abortaria o setup;
        # o cliente e os escopos entraram juntos (111f65eb), então quem tem o cliente já tem os escopos
        tarefa = next(t for t in carregar("roles/APS/tasks/main.yml")
                      if "add_scope" in str(t.get("ansible.builtin.include_role"))
                      and t.get("vars", {}).get("service_name") == "Octopus.APS")
        self.conferir(tarefa)


def ansible_available():
    try:
        return subprocess.run(["ansible-playbook", "--version"], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(ansible_available(), "ansible-playbook indisponível")
class Fat12SemAcbrTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.mkdir(os.path.join(self.dir, "vars"))
        shutil.copy(os.path.join(REPO, "roles/FAT12/vars/main.yml"), os.path.join(self.dir, "vars", "main.yml"))
        tarefas = carregar("roles/FAT12/tasks/main.yml")
        nomes = [t.get("name") for t in tarefas]
        fim = nomes.index("Adição de serviços de FAT12")
        tarefas = tarefas[:fim] + [{"name": "Resultado", "ansible.builtin.debug": {"msg": "{{ services | to_json }}"}}]
        with open(os.path.join(self.dir, "play.yml"), "w") as f:
            yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tarefas}],
                           f, allow_unicode=True, sort_keys=False)

    def services(self, **extra):
        env = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="false",
                   ANSIBLE_INVENTORY_UNPARSED_WARNING="false", ANSIBLE_RETRY_FILES_ENABLED="false", HOME=self.dir)
        p = subprocess.run(["ansible-playbook", "-i", "localhost,", "play.yml", "-e", json.dumps(extra)],
                           cwd=self.dir, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        msg = re.search(r'"msg": "(\{.*\})"', p.stdout).group(1).replace('\\"', '"')
        return json.loads(msg)

    def test_com_a_flag_nao_sobrescreve_o_acbr(self):
        sefaz = self.services(korp_sem_cofre=True)["Viasoft.Billing.CTE.SEFAZ"]
        self.assertNotIn("custom_kv_overwrite", sefaz)
        self.assertEqual(sefaz["db"], {"name": "Viasoft_Billing_CTE_SEFAZ", "type": "postgres"})

    def test_sem_a_flag_continua_igual(self):
        for extra in ({}, {"korp_sem_cofre": False}):
            with self.subTest(extra=extra):
                services = self.services(**extra)
                self.assertEqual(services["Viasoft.Billing.CTE.SEFAZ"]["custom_kv_overwrite"], ["ACBr"])
                self.assertEqual(services["Viasoft.Billing.CTE"]["db"]["name"], "Viasoft_Billing_CTE")


if __name__ == "__main__":
    unittest.main()
