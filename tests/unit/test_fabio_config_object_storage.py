"""A rota manual de /object-store/ para o gateway Windows sai do fabio quando o object-storage está instalado no Linux.

roles/infrastructure/tasks/fabio_config.yml recoloca a cada execução as linhas padrão de files/configs/fabio/config,
inclusive "route add Viasoft.ObjectStorage.Client /object-store/ http://app_server:1504/", e só tirava essa linha com
o object-storage em installed_apps.yml -> unversioned. O object-storage é instalado como app versionado
(versioned.<versão>), então a linha voltava a cada instalação de app. Como o prefixo dela é mais longo que o do
serviço registrado no Consul (/object-store), o fabio mandava os arquivos para o gateway Windows, que responde 404
("Servidor de Arquivos" no ERP desktop). Executa as tarefas reais no Ansible, com o KV no formato que o setup grava.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

import yaml

from _loader import REPO

TAREFAS = ("Validação de configuração", "Remoção de configuração de object-storage caso necessário")
LINHA = "route add Viasoft.ObjectStorage.Client /object-store/ http://app_server:1504/"
PADRAO = os.path.join(REPO, "roles/infrastructure/files/configs/fabio/config")


def tarefas_do_fabio():
    with open(os.path.join(REPO, "roles/infrastructure/tasks/fabio_config.yml")) as f:
        tarefas = yaml.safe_load(f)
    nomes = [t.get("name") for t in tarefas]
    return [tarefas[nomes.index(n)] for n in TAREFAS]


def ansible_available():
    try:
        return subprocess.run(["ansible-playbook", "--version"], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(ansible_available(), "ansible-playbook indisponível")
class FabioConfigObjectStorageTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        with open(PADRAO) as f:
            self.padrao = [l for l in f.read().split("\n") if l]
        self.assertIn(LINHA, self.padrao)
        tarefas = [{"name": "Estado lido do Consul e padrão do setup", "ansible.builtin.set_fact": {
            # como as tarefas de leitura do fabio_config.yml: o KV relido por LF, o padrão do arquivo do repositório
            "consul_fabio_config": "{{ kv_valor | split('\n') }}",
            "ansible_fabio_config": "{{ lookup('file', '" + PADRAO + "') | split('\r\n') }}"}}]
        tarefas += tarefas_do_fabio()
        tarefas.append({"name": "Resultado", "ansible.builtin.debug": {
            "msg": "RESULTADO={{ consul_fabio_config | map('trim') | select | list | to_json }}"}})
        with open(os.path.join(self.dir, "play.yml"), "w") as f:
            yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tarefas}],
                           f, allow_unicode=True, sort_keys=False)

    def rotas(self, apps_map, kv=None):
        """Roda as tarefas e devolve as linhas que o setup gravaria em fabio/config."""
        kv = self.padrao if kv is None else kv
        extra = {"kv_valor": "\r\n".join(kv), "apps_map": apps_map}  # o setup grava com CRLF
        with open(os.path.join(self.dir, "extra.json"), "w") as f:
            json.dump(extra, f)
        env = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="false",
                   ANSIBLE_INVENTORY_UNPARSED_WARNING="false", ANSIBLE_RETRY_FILES_ENABLED="false", HOME=self.dir)
        p = subprocess.run(["ansible-playbook", "-i", "localhost,", "play.yml", "-e", "@extra.json"],
                           cwd=self.dir, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
        out = p.stdout + p.stderr
        self.assertEqual(p.returncode, 0, out)
        linha = next(l for l in out.splitlines() if "RESULTADO=" in l)
        return json.loads(json.loads("{" + linha.strip().rstrip(",") + "}")["msg"].split("RESULTADO=", 1)[1])

    def test_object_storage_versionado_tira_a_rota(self):
        # formato real das QAs (qa4/qa10 em 18/12/2026): unversioned vazio, object-storage em versioned.2025.1.0
        rotas = self.rotas({"unversioned": [], "versioned": {"2024.2.0": ["LOG01_W"],
                                                             "2025.1.0": ["LOG01_W", "object-storage"]}})
        self.assertNotIn(LINHA, rotas)
        self.assertEqual(sorted(rotas), sorted(l for l in self.padrao if l != LINHA))

    def test_object_storage_sem_versao_continua_tirando_a_rota(self):
        rotas = self.rotas({"unversioned": ["object-storage"], "versioned": {}})
        self.assertNotIn(LINHA, rotas)

    def test_linha_ja_ausente_nao_volta_com_object_storage_instalado(self):
        kv = [l for l in self.padrao if l != LINHA]
        rotas = self.rotas({"unversioned": None, "versioned": {"2025.1.0": ["object-storage"]}}, kv=kv)
        self.assertNotIn(LINHA, rotas)

    def test_sem_object_storage_a_rota_para_o_windows_fica(self):
        # cliente com o ObjectStorage ainda no servidor Windows: a rota manual é a única
        for apps_map in ({"unversioned": [], "versioned": {"2025.1.0": ["LOG01_W"]}},
                         {"unversioned": None, "versioned": None},
                         {"unversioned": [], "versioned": {"2025.1.0": None}},
                         {}):
            with self.subTest(apps_map=apps_map):
                self.assertIn(LINHA, self.rotas(apps_map))

    def test_sem_object_storage_a_rota_ausente_e_recolocada(self):
        kv = [l for l in self.padrao if l != LINHA]
        self.assertIn(LINHA, self.rotas({"unversioned": [], "versioned": {"2025.1.0": ["LOG01_W"]}}, kv=kv))


if __name__ == "__main__":
    unittest.main()
