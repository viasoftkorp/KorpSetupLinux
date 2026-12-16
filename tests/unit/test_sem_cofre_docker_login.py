"""Login no Docker Hub com sem_cofre=true (Vault da nuvem fora do ar).

O token antigo da conta korp foi revogado, mas continua salvo no servidor (docker login), e com ele o pull falha até
para imagem pública. Com a flag: POST na rota onpremise-credentials do vault manager (o token de deploy vai no corpo,
nunca na URL; uma chamada só, em sem_cofre_secrets.yml, guardada em korp_sem_cofre_credenciais), logout e login com a
conta e o token recebidos; sem resposta 200, segue sem login (as imagens korp/*
são públicas), com aviso. A resposta e o login não aparecem no log.
"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import yaml

from _loader import REPO

DEFAULT_SETUP = os.path.join(REPO, "roles/utils/tasks/default/default_setup.yml")
SEM_COFRE_SECRETS = os.path.join(REPO, "roles/utils/tasks/default/sem_cofre_secrets.yml")
ROTA = "/vault/manager/server-deploy/onpremise-credentials"
TOKEN_DOCKER = "token-docker-que-nao-pode-vazar"

STUB = '''#!/usr/bin/python
import json
from ansible.module_utils.basic import AnsibleModule

def main():
    module = AnsibleModule(argument_spec=dict(
        registry_url=dict(type='str', default='https://index.docker.io/v1/', aliases=['registry', 'url']),
        username=dict(type='str'), password=dict(type='str', no_log=True),
        reauthorize=dict(type='bool', default=False), state=dict(type='str', default='present')))
    with open(%r, 'a') as f:
        f.write(json.dumps({'state': module.params['state'], 'username': module.params['username'],
                            'password_ok': module.params['password'] == %r}) + '\\n')
    import os
    if module.params['state'] == 'present' and os.environ.get('KORP_STUB_LOGIN_FALHA'):
        module.fail_json(msg='unauthorized: incorrect username or password')
    module.exit_json(changed=True)

main()
'''


def tarefas():
    with open(DEFAULT_SETUP) as f:
        return yaml.safe_load(f)[0]["block"]


def do_docker(tarefa):
    return tarefa.get("community.docker.docker_login")


def tarefas_credenciais():
    """Leitura da rota e guarda da resposta (sem_cofre_secrets.yml)."""
    with open(SEM_COFRE_SECRETS) as f:
        return [t for t in yaml.safe_load(f) if "korp_sem_cofre_credenciais" in str(t.get("register", "")) + str(
            t.get("ansible.builtin.set_fact", ""))]


def tarefas_sem_cofre():
    """As tarefas do login com a flag (bloco com when korp_sem_cofre)."""
    bloco = next(t for t in tarefas() if "block" in t and "korp_sem_cofre" in str(t.get("when")))
    return bloco


class DefinicaoTest(unittest.TestCase):
    def test_sem_a_flag_continua_igual(self):
        original = next(t for t in tarefas() if t.get("name") == "Configuração de docker")
        self.assertEqual(original["community.docker.docker_login"],
                         {"username": "{{ services_secrets.Others.Docker.Account }}",
                          "password": "{{ services_secrets.Others.Docker.AccessToken }}"})
        self.assertIn("not", str(original.get("when")))
        self.assertIn("korp_sem_cofre", str(original.get("when")))

    def test_com_a_flag(self):
        leitura, guarda = tarefas_credenciais()
        uri = leitura["ansible.builtin.uri"]
        self.assertEqual(uri["method"], "POST")
        self.assertEqual(uri["body_format"], "json")
        self.assertEqual(uri["body"], {"token": "{{ token }}"})
        self.assertTrue(uri["url"].endswith(ROTA), uri["url"])
        self.assertNotIn("token", uri["url"].replace("gateway_url", ""))
        self.assertIs(leitura.get("no_log"), True)
        self.assertIs(leitura.get("ignore_errors"), True)
        # sem_cofre_secrets.yml roda de novo no provisioning: a rota é chamada uma vez só
        for tarefa in (leitura, guarda):
            self.assertIn("korp_sem_cofre_credenciais is not defined", str(tarefa.get("when")))
        self.assertIs(guarda.get("no_log"), True)

        bloco = tarefas_sem_cofre()["block"]
        modulos = [next(k for k in t if k.startswith(("ansible.", "community.", "korp_"))) for t in bloco]
        self.assertEqual(modulos[:2], ["community.docker.docker_login", "community.docker.docker_login"])
        self.assertNotIn("ansible.builtin.uri", modulos)
        logout, login = bloco[:2]
        self.assertEqual(logout["community.docker.docker_login"].get("state"), "absent")
        self.assertIn("korp_sem_cofre_credenciais", str(login["community.docker.docker_login"]))
        self.assertIs(login.get("no_log"), True)
        self.assertIn("200", str(login.get("when")))
        self.assertIs(login.get("ignore_errors"), True)
        avisos = [t for t in bloco[2:] if t.get("ansible.builtin.include_role") == {"name": "utils", "tasks_from": "aviso"}
                  or "korp_aviso" in t]
        self.assertEqual(len(avisos), 1)


class _Gateway(BaseHTTPRequestHandler):
    status = 200
    recebidos = []
    corpo = None

    def do_POST(self):
        corpo = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _Gateway.recebidos.append((self.path, self.headers.get("Content-Type"), corpo.decode()))
        resposta = _Gateway.corpo or (json.dumps({"account": "conta-clientes", "accessToken": TOKEN_DOCKER}).encode()
                                      if _Gateway.status == 200 else b"")
        self.send_response(_Gateway.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resposta)))
        self.end_headers()
        self.wfile.write(resposta)

    def log_message(self, *args):
        pass


def ansible_available():
    try:
        return subprocess.run(["ansible-playbook", "--version"], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def sem_fqcn(tarefa):
    """Troca community.docker.docker_login pelo stub local (a coleção não está instalada nos testes)."""
    if "block" in tarefa:
        return dict(tarefa, block=[sem_fqcn(t) for t in tarefa["block"]])
    if "community.docker.docker_login" in tarefa:
        tarefa = dict(tarefa)
        tarefa["docker_login"] = tarefa.pop("community.docker.docker_login")
    return tarefa


@unittest.skipUnless(ansible_available(), "ansible-playbook indisponível")
class FluxoTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        _Gateway.recebidos = []
        self.server = HTTPServer(("127.0.0.1", 0), _Gateway)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.chamadas = os.path.join(self.dir, "chamadas.jsonl")
        os.mkdir(os.path.join(self.dir, "library"))
        with open(os.path.join(self.dir, "library", "docker_login.py"), "w") as f:
            f.write(STUB % (self.chamadas, TOKEN_DOCKER))
        with open(os.path.join(self.dir, "play.yml"), "w") as f:
            yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False,
                             "tasks": tarefas_credenciais() + tarefas_credenciais()
                             + [sem_fqcn(tarefas_sem_cofre())]}], f, allow_unicode=True, sort_keys=False)

    def run_play(self, gateway_url=None, **env_extra):
        extra = {"gateway_url": gateway_url or f"http://127.0.0.1:{self.server.server_port}", "token": "x",
                 "korp_sem_cofre": True}
        env = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="false",
                   ANSIBLE_INVENTORY_UNPARSED_WARNING="false", ANSIBLE_RETRY_FILES_ENABLED="false", HOME=self.dir,
                   ANSIBLE_LIBRARY=os.pathsep.join([os.path.join(self.dir, "library"),
                                                    os.path.join(REPO, "roles/utils/library")]),
                   **env_extra)
        p = subprocess.run(["ansible-playbook", "-i", "localhost,", "play.yml", "-v", "-e", json.dumps(extra)],
                           cwd=self.dir, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
        return p.returncode, p.stdout + p.stderr

    def chamadas_login(self):
        if not os.path.exists(self.chamadas):
            return []
        with open(self.chamadas) as f:
            return [json.loads(linha) for linha in f]

    def conferir_post(self):
        self.assertEqual(len(_Gateway.recebidos), 1, _Gateway.recebidos)
        caminho, tipo, corpo = _Gateway.recebidos[0]
        self.assertEqual(caminho, ROTA)
        self.assertIn("application/json", tipo)
        self.assertEqual(json.loads(corpo), {"token": "x"})

    def test_200_faz_logout_e_login(self):
        _Gateway.status = 200
        rc, out = self.run_play()
        self.assertEqual(rc, 0, out)
        self.conferir_post()
        self.assertEqual(self.chamadas_login(), [
            {"state": "absent", "username": None, "password_ok": False},
            {"state": "present", "username": "conta-clientes", "password_ok": True}])
        self.assertNotIn(TOKEN_DOCKER, out)

    def test_login_recusado_segue_sem_login(self):
        # PAT errado ou trocado no OCI Vault sem reiniciar o pod: a atualização segue anônima, com aviso
        _Gateway.status = 200
        rc, out = self.run_play(KORP_STUB_LOGIN_FALHA="1")
        self.assertEqual(rc, 0, out)
        self.assertEqual([c["state"] for c in self.chamadas_login()], ["absent", "present"])
        self.assertRegex(out, r"(?s)\[WARNING\]: (?:(?!\[WARNING\]).)*sem login")
        self.assertNotIn(TOKEN_DOCKER, out)

    def test_200_sem_os_campos_segue_sem_login(self):
        _Gateway.status = 200
        _Gateway.corpo = b'{}'
        self.addCleanup(setattr, _Gateway, "corpo", None)
        rc, out = self.run_play()
        self.assertEqual(rc, 0, out)
        self.assertEqual([c["state"] for c in self.chamadas_login()], ["absent"])
        self.assertRegex(out, r"(?s)\[WARNING\]: (?:(?!\[WARNING\]).)*sem login")

    def test_503_segue_sem_login(self):
        _Gateway.status = 503
        rc, out = self.run_play()
        self.assertEqual(rc, 0, out)
        self.conferir_post()
        self.assertEqual([c["state"] for c in self.chamadas_login()], ["absent"])
        self.assertRegex(out, r"(?s)\[WARNING\]: (?:(?!\[WARNING\]).)*sem login")

    def test_gateway_fora_do_ar_segue_sem_login(self):
        porta_livre = HTTPServer(("127.0.0.1", 0), _Gateway)
        url = f"http://127.0.0.1:{porta_livre.server_port}"
        porta_livre.server_close()
        rc, out = self.run_play(url)
        self.assertEqual(rc, 0, out)
        self.assertEqual([c["state"] for c in self.chamadas_login()], ["absent"])
        self.assertRegex(out, r"(?s)\[WARNING\]: (?:(?!\[WARNING\]).)*sem login")


if __name__ == "__main__":
    unittest.main()
