"""Segredos locais com sem_cofre=true: o setup não chama o vault manager (cofre da nuvem indisponível).

services_secrets passa a ser montado no próprio servidor: o KV Global do Consul (ApiWebKey, MinioConfigGateway,
OnPremiseAuth...), o container do WatchTower (token da API e webhook), os DNSs do inventário e a conta Docker padrão.
O que não tem fonte local vira SEM_COFRE_PENDENTE. Numa atualização os KVs que já existem não perdem os segredos: o
setup só sobrescreve as chaves das listas de sobrescrita, e nenhum segredo está nelas.
"""
import glob
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import jinja2
import yaml

from _loader import REPO, load

mod = load("filter_plugins/korp_sem_cofre.py", "korp_sem_cofre")
SENTINELA = mod.SENTINELA

DNS = {"api": "korp-api.local", "frontend": "korp.local", "cdn": "korp-cdn.local"}
GLOBAL = {
    "ApiWebKey": "chave-web",
    "KorpRegisterApiKey": "chave-registro",
    "GatewayFrontendUrl": "https://frontend.exemplo",
    "GatewayCdnUrl": "https://cdn.exemplo",
    "MinioConfigGateway": {"EndPoint": "minio.exemplo:9000", "AccessKeyID": "acesso-local",
                           "SecretAccessKey": "segredo-local", "useSSL": True},
    "OnPremiseAuth": {"ClientId": "OnPremise_x", "ClientSecret": "segredo-onpremise"},
}
WATCHTOWER_ENV = ["PATH=/bin", "WATCHTOWER_HTTP_API_TOKEN=token-api", "REPO_USER=korp",
                  "WATCHTOWER_NOTIFICATION_MSTEAMS_HOOK_URL=https://hook.exemplo/x=y"]


CREDENCIAIS = {"account": "conta-clientes", "accessToken": "token-docker",
               "checkEnvironmentAuthorization": {"client": "cliente-welcome", "secret": "segredo-welcome"}}


def montar(global_kv=GLOBAL, watchtower_env=WATCHTOWER_ENV, credenciais=None):
    return mod.korp_sem_cofre_secrets(global_kv, watchtower_env, DNS, "korp", credenciais)


# services_secrets.A.B, services_secrets['A.B'].C, services_secrets.A['B.C'] e services_secrets.get('A', {}).get(...)
_SEGMENTO = re.compile(r"""\.get\(\s*['"]([^'"]+)['"][^)]*\)|\[\s*['"]([^'"]+)['"]\s*\]|\.(?!get\()(\w+)""")


def caminhos_usados():
    arquivos = (glob.glob(os.path.join(REPO, "roles/**/*.yml"), recursive=True)
                + glob.glob(os.path.join(REPO, "roles/**/*.yaml"), recursive=True)
                + glob.glob(os.path.join(REPO, "roles/**/*.j2"), recursive=True)
                + [os.path.join(REPO, "main.yml")])
    caminhos = set()
    for arquivo in arquivos:
        with open(arquivo, encoding="utf-8") as f:
            texto = f.read()
        for inicio in re.finditer(r"services_secrets", texto):
            pos, segmentos = inicio.end(), []
            while True:
                m = _SEGMENTO.match(texto, pos)
                if not m:
                    break
                segmentos.append(next(g for g in m.groups() if g))
                pos = m.end()
            if segmentos:
                caminhos.add((os.path.relpath(arquivo, REPO), tuple(segmentos)))
    return caminhos


def render(relpath, **variaveis):
    class Placeholder(jinja2.ChainableUndefined):
        def __str__(self):
            return "indefinida"

    env = jinja2.Environment(undefined=Placeholder, trim_blocks=True)
    env.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("true", "1", "yes")
    with open(os.path.join(REPO, relpath), encoding="utf-8") as f:
        return env.from_string(f.read()).render(**variaveis)


class FiltroTest(unittest.TestCase):
    def test_cobre_todas_as_chaves_usadas(self):
        segredos = montar()["services_secrets"]
        caminhos = caminhos_usados()
        self.assertGreater(len(caminhos), 40)
        for arquivo, caminho in sorted(caminhos):
            with self.subTest(arquivo=arquivo, caminho=caminho):
                valor = segredos
                for segmento in caminho:
                    self.assertIsInstance(valor, dict)
                    self.assertIn(segmento, valor)
                    valor = valor[segmento]

    def test_sem_fonte_local_vira_sentinela(self):
        s = montar()["services_secrets"]
        self.assertEqual(s["Others"]["ACBr"]["ClientSecret"], SENTINELA)
        self.assertEqual(s["Viasoft.Approval"]["FirebaseMessaging"]["GoogleCredential"]["private_key"], SENTINELA)
        self.assertEqual(s["Others"]["CustomOauthClients"]["Octopus.APS"], SENTINELA)

    def test_global_vem_do_kv(self):
        r = montar()
        g = r["services_secrets"]["Global"]
        self.assertEqual(g["ApiWebKey"], "chave-web")
        self.assertEqual(g["KorpRegisterApiKey"], "chave-registro")
        self.assertEqual(g["GatewayFrontendUrl"], "https://frontend.exemplo")
        self.assertEqual(g["GatewayCdnUrl"], "https://cdn.exemplo")
        self.assertEqual(g["MinioConfigGateway"]["EndPoint"], "minio.exemplo:9000")
        self.assertEqual(g["MinioConfigGateway"]["useSSL"], "true")
        self.assertEqual(r["minio_gateway_config"], {"AccessKey": "acesso-local", "SecretKey": "segredo-local"})
        self.assertEqual(r["onpremise_auth_config"], {"ClientId": "OnPremise_x", "ClientSecret": "segredo-onpremise"})

    def test_global_em_texto(self):
        self.assertEqual(montar(json.dumps(GLOBAL))["minio_gateway_config"]["AccessKey"], "acesso-local")

    def test_global_incompleto(self):
        for global_kv in ({}, None, "", {"MinioConfigGateway": {"useSSL": "true"}}):
            with self.subTest(global_kv=global_kv):
                r = montar(global_kv)
                g = r["services_secrets"]["Global"]
                self.assertEqual(g["ApiWebKey"], SENTINELA)
                self.assertIn(g["MinioConfigGateway"]["useSSL"], ("true", "false"))
                self.assertEqual(r["minio_gateway_config"]["AccessKey"], SENTINELA)
                self.assertEqual(r["onpremise_auth_config"]["ClientSecret"], SENTINELA)
                kv = json.loads(render("roles/infrastructure/templates/consul_kv/global.json.j2",
                                       services_secrets=r["services_secrets"],
                                       minio_gateway_config=r["minio_gateway_config"],
                                       onpremise_auth_config=r["onpremise_auth_config"], dns=DNS))
                self.assertIsInstance(kv["MinioConfigGateway"]["useSSL"], bool)
        self.assertEqual(montar({"MinioConfigGateway": {"useSSL": "true"}})["services_secrets"]["Global"]
                         ["MinioConfigGateway"]["useSSL"], "true")
        self.assertEqual(montar({})["services_secrets"]["Global"]["MinioConfigGateway"]["useSSL"], "false")

    # CheckEnvironmentAuthorization atual: vem da rota onpremise-credentials do vault manager
    def test_check_environment_da_nuvem(self):
        segredos = montar(credenciais=CREDENCIAIS)["services_secrets"]
        self.assertEqual(segredos["Viasoft.WelcomePage.Dashboard"]["CheckEnvironmentAuthorization"],
                         {"Client": "cliente-welcome", "Secret": "segredo-welcome"})

    def test_check_environment_sem_resposta_vira_sentinela(self):
        for credenciais in (None, {}, {"checkEnvironmentAuthorization": None},
                            {"checkEnvironmentAuthorization": {"client": "c", "secret": ""}},
                            {"checkEnvironmentAuthorization": "texto"}):
            with self.subTest(credenciais=credenciais):
                segredos = montar(credenciais=credenciais)["services_secrets"]
                self.assertEqual(segredos["Viasoft.WelcomePage.Dashboard"]["CheckEnvironmentAuthorization"],
                                 {"Client": mod.SENTINELA, "Secret": mod.SENTINELA})

    def test_docker_e_dns(self):
        o = montar()["services_secrets"]["Others"]
        self.assertEqual(o["Docker"], {"Account": "korp", "AccessToken": "", "ImageSuffix": ""})
        self.assertEqual(o["DNSs"], DNS)

    def test_watchtower_do_container(self):
        w = montar()["services_secrets"]["Others"]["WatchTower"]
        self.assertEqual(w["ApiToken"], "token-api")
        self.assertEqual(w["WebHooks"]["MsTeams"], "https://hook.exemplo/x=y")

    def test_sem_watchtower(self):
        for env in (None, [], ["PATH=/bin"]):
            with self.subTest(env=env):
                w = montar(watchtower_env=env)["services_secrets"]["Others"]["WatchTower"]
                self.assertGreaterEqual(len(w["ApiToken"]), 32)
                self.assertNotEqual(w["ApiToken"], SENTINELA)
                self.assertEqual(w["WebHooks"]["MsTeams"], "")

    def test_cada_chamada_e_independente(self):
        a = montar()
        a["services_secrets"]["Others"]["ACBr"]["ClientId"] = "alterado"
        self.assertEqual(montar()["services_secrets"]["Others"]["ACBr"]["ClientId"], SENTINELA)


class TemplatesTest(unittest.TestCase):
    COMPOSE = "roles/infrastructure/templates/composes/infrastructure-compose.yml.j2"
    SCRIPT = "roles/infrastructure/templates/scripts/containers_update.sh.j2"

    def env_watchtower(self, **variaveis):
        compose = yaml.safe_load(render(self.COMPOSE, **variaveis))
        return compose["services"]["watchtower"]["environment"]

    def test_compose_sem_credencial(self):
        env = self.env_watchtower(korp_sem_cofre=True, services_secrets=montar()["services_secrets"])
        nomes = [e.split("=", 1)[0] for e in env]
        self.assertNotIn("REPO_USER", nomes)
        self.assertNotIn("REPO_PASS", nomes)
        self.assertIn("WATCHTOWER_HTTP_API_TOKEN=token-api", env)
        self.assertIn("WATCHTOWER_NOTIFICATIONS=msteams", env)

    def test_compose_sem_webhook(self):
        segredos = montar(watchtower_env=None)["services_secrets"]
        env = self.env_watchtower(korp_sem_cofre=True, services_secrets=segredos)
        self.assertFalse([e for e in env if e.startswith("WATCHTOWER_NOTIFICATION")])

    def test_compose_sem_a_flag_continua_igual(self):
        segredos = {"Others": {"Docker": {"Account": "conta", "AccessToken": "senha"},
                               "WatchTower": {"ApiToken": "t", "WebHooks": {"MsTeams": "h"}}}}
        for flag in ({}, {"korp_sem_cofre": False}):
            with self.subTest(flag=flag):
                env = self.env_watchtower(services_secrets=segredos, **flag)
                for esperado in ("WATCHTOWER_HTTP_API_TOKEN=t", "REPO_USER=conta", "REPO_PASS=senha",
                                 "WATCHTOWER_NOTIFICATIONS=msteams", "WATCHTOWER_NOTIFICATION_MSTEAMS_HOOK_URL=h"):
                    self.assertIn(esperado, env)

    def test_containers_update_sem_credencial(self):
        segredos = {"Others": {"Docker": {"Account": "conta", "AccessToken": "senha"}}}
        com = render(self.SCRIPT, korp_sem_cofre=True, services_secrets=segredos)
        self.assertNotIn("REPO_USER", com)
        self.assertNotIn("REPO_PASS", com)
        self.assertIn("watchtower", com)
        sem = render(self.SCRIPT, services_secrets=segredos)
        self.assertIn("REPO_USER=conta", sem)
        self.assertIn("REPO_PASS=senha", sem)


class _Nuvem(BaseHTTPRequestHandler):
    """Gateway da nuvem (só o TenantManagement responde) e Consul do servidor, num processo só."""
    chamadas = []

    def responder(self, status, corpo=b""):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        _Nuvem.chamadas.append(self.path)
        if self.path == "/TenantManagement/server-deploy/token/x":
            return self.responder(200, json.dumps({"tenantId": "t-1", "version": "2025.1.0"}).encode())
        if self.path.startswith("/v1/kv/Global"):
            return self.responder(200, json.dumps(GLOBAL).encode())
        if self.path == "/v1/status/leader":
            return self.responder(200, b'"127.0.0.1:8300"')
        return self.responder(500)

    def do_POST(self):
        corpo = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _Nuvem.chamadas.append("POST " + self.path)
        if self.path == "/vault/manager/server-deploy/onpremise-credentials" and json.loads(corpo) == {"token": "x"}:
            return self.responder(200, json.dumps(CREDENCIAIS).encode())
        return self.responder(404)

    def log_message(self, *args):
        pass


def ansible_available():
    try:
        return subprocess.run(["ansible-playbook", "--version"], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def tarefas_entre(relpath, primeira, ultima_exclusiva=None, ultima_inclusiva=None, dentro_do_bloco=False):
    with open(os.path.join(REPO, relpath)) as f:
        tarefas = yaml.safe_load(f)
    if dentro_do_bloco:
        tarefas = tarefas[0]["block"]
    nomes = [t.get("name") for t in tarefas]
    fim = nomes.index(ultima_exclusiva) if ultima_exclusiva else nomes.index(ultima_inclusiva) + 1
    return tarefas[nomes.index(primeira):fim]


@unittest.skipUnless(ansible_available(), "ansible-playbook indisponível")
class SemChamadaAoVaultManagerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        _Nuvem.chamadas = []
        self.server = HTTPServer(("127.0.0.1", 0), _Nuvem)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        # docker sem o container watchtower
        bindir = os.path.join(self.dir, "bin")
        os.mkdir(bindir)
        with open(os.path.join(bindir, "docker"), "w") as f:
            f.write("#!/bin/sh\necho 'Error: No such object: watchtower' >&2\nexit 1\n")
        os.chmod(os.path.join(bindir, "docker"), stat.S_IRWXU)
        self.path = bindir + os.pathsep + os.environ["PATH"]

        tarefas = tarefas_entre("roles/utils/tasks/default/variables_setup.yml", "Validação de token",
                                ultima_exclusiva="Definição de containers_cert_path para custom", dentro_do_bloco=True)
        tarefas += tarefas_entre("roles/infrastructure/tasks/main.yml", "Leitura de configuração de minio da nuvem",
                                 ultima_inclusiva="Definição de minio_gateway_config")
        tarefas.append({"name": "Resultado", "ansible.builtin.debug": {"msg": "{{ {"
                        "'minio': minio_gateway_config.AccessKey, 'onpremise': onpremise_auth_config.ClientId, "
                        "'apiwebkey': services_secrets.Global.ApiWebKey, 'tenant': tenant_id, "
                        "'welcome': services_secrets['Viasoft.WelcomePage.Dashboard'].CheckEnvironmentAuthorization.Client"
                        "} | to_json }}"}})
        with open(os.path.join(self.dir, "play.yml"), "w") as f:
            yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tarefas}],
                           f, allow_unicode=True, sort_keys=False)

    def run_play(self, **extra):
        url = f"http://127.0.0.1:{self.server.server_port}"
        # korp_consul_local_port: porta fechada (discard), o servidor ainda sem a porta local do Consul
        variaveis = dict({"gateway_url": url, "korp_consul_url": url, "korp_consul_local_port": 9, "token": "x",
                          "dns": DNS, "role_path": os.path.join(REPO, "roles/utils")}, **extra)
        env = dict(os.environ, PATH=self.path, ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="false",
                   ANSIBLE_INVENTORY_UNPARSED_WARNING="false", ANSIBLE_RETRY_FILES_ENABLED="false", HOME=self.dir,
                   ANSIBLE_FILTER_PLUGINS=os.path.join(REPO, "filter_plugins"))
        p = subprocess.run(["ansible-playbook", "-i", "localhost,", "play.yml", "-e", json.dumps(variaveis)],
                           cwd=self.dir, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
        return p.returncode, p.stdout + p.stderr

    def test_sem_chamada_ao_vault_manager(self):
        # O cofre (secrets/{token}) não é chamado; do vault manager, só a rota onpremise-credentials (token no corpo)
        rc, out = self.run_play(korp_sem_cofre=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual([c for c in _Nuvem.chamadas if "/vault/manager/" in c],
                         ["POST /vault/manager/server-deploy/onpremise-credentials"])
        self.assertNotIn("segredo-welcome", out)
        self.assertIn("/TenantManagement/server-deploy/token/x", _Nuvem.chamadas)
        resultado = re.search(r'"msg": "(\{.*\})"', out).group(1).replace('\\"', '"')
        self.assertEqual(json.loads(resultado), {"minio": "acesso-local", "onpremise": "OnPremise_x",
                                                 "apiwebkey": "chave-web", "tenant": "t-1",
                                                 "welcome": "cliente-welcome"})

    def test_le_o_consul_pela_porta_local(self):
        # Acesso ao Consul com autenticação: a 8500 (korp_consul_url) é do nginx e recusaria; a porta local responde
        rc, out = self.run_play(korp_sem_cofre=True, korp_consul_local_port=self.server.server_port,
                                korp_consul_url="http://127.0.0.1:9")
        self.assertEqual(rc, 0, out)
        self.assertIn("/v1/status/leader", _Nuvem.chamadas)
        self.assertIn("/v1/kv/Global?raw", _Nuvem.chamadas)

    def test_sem_a_porta_local_le_pelo_korp_consul_url(self):
        rc, out = self.run_play(korp_sem_cofre=True)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("/v1/status/leader", _Nuvem.chamadas)
        self.assertIn("/v1/kv/Global?raw", _Nuvem.chamadas)

    def test_sem_a_flag_chama_o_vault_manager(self):
        rc, out = self.run_play()
        self.assertNotEqual(rc, 0, out)
        self.assertIn("/vault/manager/server-deploy/secrets/x", _Nuvem.chamadas)


if __name__ == "__main__":
    unittest.main()
