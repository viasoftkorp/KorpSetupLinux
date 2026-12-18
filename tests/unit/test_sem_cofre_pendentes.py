"""KVs criados nesta execução com segredo pendente (sem_cofre=true).

Um KV que já existe guarda os próprios segredos; um KV criado agora (serviço novo na versão) recebe a sentinela
SEM_COFRE_PENDENTE onde o segredo viria do cofre. O fim do setup lista esses KVs para alguém completar à mão.
Os dois caminhos de cadastro acumulam no mesmo fato: o lote (add_services_batch.yml) e o individual (ensure_kv.yml).
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

from _loader import REPO, load, load_module_utils

mod = load("filter_plugins/korp_sem_cofre.py", "korp_sem_cofre")
S = mod.SENTINELA
merge = load_module_utils()
batch = load("roles/utils/library/korp_consul_kv_batch.py", "korp_consul_kv_batch")


def render(servico, kv):
    return {"korp_svc": servico, "ansible_facts": {"korp_rendered_kv": kv}}


class FiltroTest(unittest.TestCase):
    def test_filtro(self):
        render_results = [
            render("Criado.ComSentinela", {"A": {"Secret": S}}),
            render("Criado.ComSentinelaEmTexto", json.dumps({"A": S})),
            render("Criado.SemSentinela", {"A": "x"}),
            render("Alterado.ComSentinela", {"A": S}),
            render("Igual.ComSentinela", {"A": S}),
            render("Conflito.ComSentinela", {"A": S}),
            {"korp_svc": "Pulado", "skipped": True},
        ]
        batch_results = [
            {"key": "Criado.ComSentinela", "action": "created"},
            {"key": "Criado.ComSentinelaEmTexto", "action": "created"},
            {"key": "Criado.SemSentinela", "action": "created"},
            {"key": "Alterado.ComSentinela", "action": "updated"},
            {"key": "Igual.ComSentinela", "action": "unchanged"},
            {"key": "Conflito.ComSentinela", "action": "cas_conflict"},
        ]
        self.assertEqual(mod.korp_sem_cofre_pendentes(render_results, batch_results),
                         ["Criado.ComSentinela", "Criado.ComSentinelaEmTexto"])

    def test_kv_existente_sem_chaves_de_segredo(self):
        # KV que já existia e ficou sem uma chave nova que dependia do cofre (updated ou unchanged): também pendente
        render_results = [render("Alterado.SemChave", {"A": "x"}), render("Igual.SemChave", {"A": "x"}),
                          render("Alterado.Completo", {"A": "x"})]
        batch_results = [{"key": "Alterado.SemChave", "action": "updated", "pending_keys": ["Nuvem"]},
                         {"key": "Igual.SemChave", "action": "unchanged", "pending_keys": ["Nuvem"]},
                         {"key": "Alterado.Completo", "action": "updated"}]
        self.assertEqual(mod.korp_sem_cofre_pendentes(render_results, batch_results),
                         ["Alterado.SemChave", "Igual.SemChave"])

    def test_vazio(self):
        self.assertEqual(mod.korp_sem_cofre_pendentes([], []), [])
        self.assertEqual(mod.korp_sem_cofre_pendentes(None, None), [])

    def test_registrado(self):
        self.assertIn("korp_sem_cofre_pendentes", mod.FilterModule().filters())


class MergeTest(unittest.TestCase):
    """Chave de segredo nova num KV que já existe: o merge a acrescentaria com a sentinela, e o merge seguinte (com o
    cofre de volta) não a trocaria mais (o valor atual vence). Com o marcador ela fica de fora e é informada."""

    def test_chave_nova_com_sentinela_fica_de_fora(self):
        current = {"A": "1", "Emissao": {"X": "atual"}}
        new = {"A": "2", "Nuvem": {"Secret": S}, "Nova": "sem segredo", "Emissao": {"X": "novo"}}
        novo, chaves, pendentes = merge.korp_sem_pendentes(current, new, ["Emissao.X"], S)
        self.assertEqual(novo, {"A": "2", "Nova": "sem segredo", "Emissao": {"X": "novo"}})
        self.assertEqual(chaves, ["Emissao.X"])
        self.assertEqual(pendentes, ["Nuvem"])
        self.assertEqual(merge.merge_kv(current, novo, chaves),
                         {"A": "1", "Nova": "sem segredo", "Emissao": {"X": "novo"}})

    def test_chave_existente_com_sentinela_mantem_o_atual(self):
        current = {"Nuvem": {"Secret": "real"}}
        novo, chaves, pendentes = merge.korp_sem_pendentes(current, {"Nuvem": {"Secret": S}}, [], S)
        self.assertEqual(merge.merge_kv(current, novo, chaves), {"Nuvem": {"Secret": "real"}})
        self.assertEqual(pendentes, [])

    def test_sobrescrita_com_sentinela_nao_acontece(self):
        current = {"ACBr": {"Secret": "real"}, "B": "1"}
        novo, chaves, pendentes = merge.korp_sem_pendentes(current, {"ACBr": {"Secret": S}, "B": "2"}, ["ACBr", "B"], S)
        self.assertEqual(chaves, ["B"])
        self.assertEqual(pendentes, ["ACBr"])
        self.assertEqual(merge.merge_kv(current, novo, chaves), {"ACBr": {"Secret": "real"}, "B": "2"})

    def test_sem_marcador_nada_muda(self):
        new = {"Nuvem": {"Secret": S}}
        self.assertEqual(merge.korp_sem_pendentes({}, new, ["Nuvem"], None), (new, ["Nuvem"], []))


class _FakeKV:
    def __init__(self, data=None):
        self.data = {k: merge.to_nice_json(v).encode() for k, v in (data or {}).items()}

    def get(self, key):
        return 1, ({"Key": key, "Value": self.data[key]} if key in self.data else None)

    def put(self, key, value, cas=None):
        if cas == 0 and key in self.data:
            return False
        self.data[key] = value.encode()
        return True


class LoteTest(unittest.TestCase):
    def test_lote_com_marcador(self):
        kv = _FakeKV({"Existente": {"A": "1"}})
        res = batch.ensure_kvs(kv, [
            {"key": "Existente", "new_kv": {"A": "2", "Nuvem": {"Secret": S}}, "has_custom_kv_overwrite": False},
            {"key": "Novo", "new_kv": {"Nuvem": {"Secret": S}}, "has_custom_kv_overwrite": False},
        ], [], None, False, [], pending_marker=S)
        self.assertEqual(json.loads(kv.data["Existente"]), {"A": "1"})
        self.assertEqual(json.loads(kv.data["Novo"]), {"Nuvem": {"Secret": S}})
        self.assertEqual(res["results"], [{"key": "Existente", "action": "unchanged", "pending_keys": ["Nuvem"]},
                                          {"key": "Novo", "action": "created"}])

    def test_lote_sem_marcador_continua_igual(self):
        kv = _FakeKV({"Existente": {"A": "1"}})
        res = batch.ensure_kvs(kv, [{"key": "Existente", "new_kv": {"Nuvem": {"Secret": S}},
                                     "has_custom_kv_overwrite": False}], [], None, False, [])
        self.assertEqual(json.loads(kv.data["Existente"]), {"A": "1", "Nuvem": {"Secret": S}})
        self.assertEqual(res["results"], [{"key": "Existente", "action": "updated"}])


class DefinicaoTest(unittest.TestCase):
    def test_aviso_final(self):
        # Na tela de progresso (progress=true) só os warnings aparecem: o aviso é um warning (korp_aviso), no fim do
        # setup e também no tratamento de erro (KVs criados antes da falha)
        for relpath in ("roles/finishing/tasks/main.yml", "roles/finishing/tasks/error.yml"):
            with self.subTest(relpath):
                with open(os.path.join(REPO, relpath)) as f:
                    tarefas = yaml.safe_load(f)
                aviso = [t for t in tarefas if "korp_sem_cofre_pendentes" in str(t.get("when"))]
                self.assertEqual(len(aviso), 1)
                self.assertIn("length > 0", str(aviso[0]["when"]))
                self.assertEqual(aviso[0]["ansible.builtin.include_role"], {"name": "utils", "tasks_from": "aviso"})
                msg = str(aviso[0]["vars"]["korp_aviso_msg"])
                self.assertIn("korp_sem_cofre_pendentes | unique", msg)
                self.assertIn("SEM_COFRE_PENDENTE", msg)
                self.assertIn("à mão", msg)

    def test_lote_acumula(self):
        with open(os.path.join(REPO, "roles/utils/tasks/services/add_services_batch.yml")) as f:
            tarefas = yaml.safe_load(f)
        acumulo = [t for t in tarefas if "korp_sem_cofre_pendentes" in str(t.get("ansible.builtin.set_fact"))]
        self.assertEqual(len(acumulo), 1)
        fato = acumulo[0]["ansible.builtin.set_fact"]["korp_sem_cofre_pendentes"]
        self.assertIn("korp_sem_cofre_pendentes | default([])", fato)
        self.assertIn("korp_kv_render.results", fato)
        self.assertIn("korp_kv_batch_result.results", fato)
        self.assertIn("korp_sem_cofre", str(acumulo[0]["when"]))
        self.assertIn("korp_kv_batch_result.results is defined", str(acumulo[0]["when"]))
        garantia = next(t for t in tarefas if "korp_consul_kv_batch" in t)["korp_consul_kv_batch"]
        self.assertIn("SEM_COFRE_PENDENTE", garantia["pending_marker"])
        self.assertIn("korp_sem_cofre", garantia["pending_marker"])


STUB_CONSUL = '''#!/usr/bin/python
import json, os
from ansible.module_utils.basic import AnsibleModule

def main():
    module = AnsibleModule(argument_spec=dict(key=dict(type='str'), value=dict(type='str'), cas=dict(type='str')))
    existente = os.environ.get('KORP_STUB_KV')
    if module.params['value'] is None:
        data = {'Key': module.params['key'], 'Value': existente} if existente else None
        module.exit_json(changed=False, data=data)
    with open(os.environ['KORP_STUB_GRAVADO'], 'w') as f:
        f.write(module.params['value'])
    module.exit_json(changed=not existente)

main()
'''


def ansible_available():
    try:
        return subprocess.run(["ansible-playbook", "--version"], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def sem_fqcn(tarefa):
    """consul_kv do community.general (não instalado nos testes) vira o stub."""
    tarefa = dict(tarefa)
    if "block" in tarefa:
        tarefa["block"] = [sem_fqcn(t) for t in tarefa["block"]]
    if "community.general.consul_kv" in tarefa:
        tarefa["korp_stub_consul_kv"] = tarefa.pop("community.general.consul_kv")
    return tarefa


@unittest.skipUnless(ansible_available(), "ansible-playbook indisponível")
class CaminhoIndividualTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.mkdir(os.path.join(self.dir, "library"))
        with open(os.path.join(self.dir, "library", "korp_stub_consul_kv.py"), "w") as f:
            f.write(STUB_CONSUL)
        with open(os.path.join(REPO, "roles/utils/tasks/consul_kv/ensure_kv.yml")) as f:
            tarefas = yaml.safe_load(f)
        # new_kv vem do chamador; o bloco de KV existente roda com o consul_kv.py da role utils
        tarefas = [sem_fqcn(t) for t in tarefas if t.get("name") != "Validação de new_kv"]
        tarefas.append({"name": "Resultado", "ansible.builtin.debug": {
            "msg": "{{ korp_sem_cofre_pendentes | default(['nenhum']) | to_json }}"}})
        with open(os.path.join(self.dir, "play.yml"), "w") as f:
            yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tarefas}],
                           f, allow_unicode=True, sort_keys=False)

    def pendentes(self, existente=None, **extra):
        variaveis = dict({"service_name": "Viasoft.Novo", "new_kv": {"Segredo": S}, "default_kv_overwrite": [],
                          "korp_sem_cofre_pendentes": ["Viasoft.Anterior"]}, **extra)
        env = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="false",
                   ANSIBLE_INVENTORY_UNPARSED_WARNING="false", ANSIBLE_RETRY_FILES_ENABLED="false", HOME=self.dir,
                   ANSIBLE_LIBRARY=os.pathsep.join([os.path.join(self.dir, "library"),
                                                    os.path.join(REPO, "roles/utils/library")]),
                   ANSIBLE_MODULE_UTILS=os.path.join(REPO, "roles/utils/module_utils"),
                   KORP_STUB_GRAVADO=os.path.join(self.dir, "gravado.json"))
        if existente:
            env["KORP_STUB_KV"] = existente
        # korp_sem_cofre_pendentes como variável de play (não extra var), para o set_fact poder acumular sobre ela
        with open(os.path.join(self.dir, "play.yml")) as f:
            play = yaml.safe_load(f)
        play[0]["vars"] = variaveis
        with open(os.path.join(self.dir, "play.yml"), "w") as f:
            yaml.safe_dump(play, f, allow_unicode=True, sort_keys=False)
        p = subprocess.run(["ansible-playbook", "-i", "localhost,", "play.yml"], cwd=self.dir, env=env,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return json.loads(re.search(r'"msg": "(\[.*\])"', p.stdout).group(1).replace('\\"', '"'))

    def test_caminho_individual(self):
        self.assertEqual(self.pendentes(korp_sem_cofre=True), ["Viasoft.Anterior", "Viasoft.Novo"])

    def gravado(self):
        with open(os.path.join(self.dir, "gravado.json")) as f:
            return json.loads(f.read())

    def test_kv_existente_nao_pendente(self):
        self.assertEqual(self.pendentes(existente=json.dumps({"Segredo": "real"}), korp_sem_cofre=True),
                         ["Viasoft.Anterior"])
        self.assertEqual(self.gravado(), {"Segredo": "real"})

    def test_kv_existente_sem_a_chave_de_segredo(self):
        # Chave de segredo nova num KV que já existe: fica de fora (não grava a sentinela) e o serviço é informado
        self.assertEqual(self.pendentes(existente=json.dumps({"A": "1"}), korp_sem_cofre=True),
                         ["Viasoft.Anterior", "Viasoft.Novo"])
        self.assertEqual(self.gravado(), {"A": "1"})

    def test_kv_existente_sem_a_flag_continua_igual(self):
        self.assertEqual(self.pendentes(existente=json.dumps({"A": "1"})), ["Viasoft.Anterior"])
        self.assertEqual(self.gravado(), {"A": "1", "Segredo": S})

    def test_sem_sentinela_nao_pendente(self):
        self.assertEqual(self.pendentes(korp_sem_cofre=True, new_kv={"Segredo": "x"}), ["Viasoft.Anterior"])

    def test_sem_a_flag(self):
        self.assertEqual(self.pendentes(), ["Viasoft.Anterior"])


@unittest.skipUnless(ansible_available(), "ansible-playbook indisponível")
class AvisoTest(unittest.TestCase):
    def test_aviso_e_warning(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        with open(os.path.join(d, "play.yml"), "w") as f:
            yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": [
                {"name": "Aviso", "ansible.builtin.include_role": {"name": "utils", "tasks_from": "aviso"},
                 "vars": {"korp_aviso_msg": "AVISO-DE-TESTE"}}]}], f)
        env = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="false", HOME=d,
                   ANSIBLE_INVENTORY_UNPARSED_WARNING="false", ANSIBLE_ROLES_PATH=os.path.join(REPO, "roles"))
        p = subprocess.run(["ansible-playbook", "-i", "localhost,", "play.yml"], cwd=d, env=env,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        # o callback padrão, como o korp_progress, mostra os warnings do resultado da tarefa
        self.assertIn("[WARNING]: AVISO-DE-TESTE", p.stdout + p.stderr)


class SobrescritaCheckEnvironmentTest(unittest.TestCase):
    """CheckEnvironmentAuthorization (Viasoft.WelcomePage.Dashboard): com sem_cofre=true o KV
    que já existe recebe o valor novo da rota onpremise-credentials; sem resposta (sentinela), fica o valor atual."""
    CAMINHOS = ["CheckEnvironmentAuthorization.Client", "CheckEnvironmentAuthorization.Secret"]

    def setUp(self):
        with open(os.path.join(REPO, "group_vars/all")) as f:
            self.group_vars = yaml.safe_load(f)

    def test_lista_so_com_os_dois_caminhos(self):
        self.assertEqual(self.group_vars["korp_sem_cofre_kv_overwrite"], self.CAMINHOS)
        self.assertNotIn("CheckEnvironmentAuthorization.Secret", self.group_vars["default_kv_overwrite"])

    def test_lote_e_individual_usam_a_lista_so_com_a_flag(self):
        for relpath in ("roles/utils/tasks/services/add_services_batch.yml",
                        "roles/utils/tasks/consul_kv/ensure_kv.yml"):
            with open(os.path.join(REPO, relpath)) as f:
                texto = f.read()
            with self.subTest(relpath=relpath):
                self.assertRegex(texto, r"korp_sem_cofre_kv_overwrite \| default\(\[\]\) if \(korp_sem_cofre \| default\(false\) \| bool\)")

    def kv(self, novo, atual):
        chaves = self.group_vars["default_kv_overwrite"] + self.group_vars["korp_sem_cofre_kv_overwrite"]
        kv = type("KV", (), {})()
        guardado = {"Value": json.dumps(atual).encode()}
        escrito = []
        kv.get = lambda chave: (None, guardado)
        kv.put = lambda chave, valor, **kw: escrito.append(json.loads(valor)) or True
        batch.ensure_kvs(kv, [{"key": "Viasoft.WelcomePage.Dashboard", "new_kv": novo}], chaves, None, False, [], S)
        return escrito[0] if escrito else atual

    def test_kv_existente_recebe_o_secret_novo(self):
        atual = {"CheckEnvironmentAuthorization": {"Client": "cliente", "Secret": "antigo"}, "CmsUrl": "local"}
        novo = {"CheckEnvironmentAuthorization": {"Client": "cliente", "Secret": "novo"}, "CmsUrl": "padrao"}
        self.assertEqual(self.kv(novo, atual),
                         {"CheckEnvironmentAuthorization": {"Client": "cliente", "Secret": "novo"}, "CmsUrl": "local"})

    def test_sem_resposta_mantem_o_atual(self):
        atual = {"CheckEnvironmentAuthorization": {"Client": "cliente", "Secret": "antigo"}}
        novo = {"CheckEnvironmentAuthorization": {"Client": S, "Secret": S}}
        self.assertEqual(self.kv(novo, atual), atual)


def _tarefa(relpath, trecho):
    with open(os.path.join(REPO, relpath)) as f:
        tarefas = yaml.safe_load(f)
    achadas = [t for t in tarefas if trecho in str(t.get("name", ""))]
    assert len(achadas) == 1, (relpath, trecho, [t.get("name") for t in tarefas])
    return dict(achadas[0])


@unittest.skipUnless(ansible_available(), "ansible-playbook indisponível")
class ReinicioWelcomePageTest(unittest.TestCase):
    """O Viasoft.WelcomePage.Dashboard (korp.sdk Go) lê o KV uma vez, na partida: com sem_cofre=true, KV alterado de um
    serviço de korp_sem_cofre_reinicio_kv reinicia o container no fim da infrastructure-desktop (a imagem pode não mudar,
    e então o compose não o recria)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        bindir = os.path.join(self.dir, "bin")
        os.mkdir(bindir)
        self.chamadas = os.path.join(self.dir, "docker.log")
        with open(os.path.join(bindir, "docker"), "w") as f:
            f.write("#!/bin/sh\necho \"$@\" >> %s\n"
                    "case \"$1\" in ps) echo id-welcome ;; esac\n" % self.chamadas)
        os.chmod(os.path.join(bindir, "docker"), 0o755)
        self.path = bindir + os.pathsep + os.environ["PATH"]
        with open(os.path.join(REPO, "group_vars/all")) as f:
            self.group_vars = yaml.safe_load(f)

    def test_lista(self):
        self.assertEqual(self.group_vars["korp_sem_cofre_reinicio_kv"], ["Viasoft.WelcomePage.Dashboard"])

    def rodar(self, resultados, sem_cofre=True):
        registro = _tarefa("roles/utils/tasks/services/add_services_batch.yml", "pedem reinício")
        reinicio = _tarefa("roles/infrastructure-desktop/tasks/main.yml", "Reinício")
        self.assertIs(reinicio.pop("become"), True)
        with open(os.path.join(self.dir, "play.yml"), "w") as f:
            yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False,
                             "tasks": [registro, registro, reinicio]}], f, allow_unicode=True, sort_keys=False)
        variaveis = {"id": "infrastructure-desktop", "korp_sem_cofre": sem_cofre,
                     "korp_sem_cofre_reinicio_kv": self.group_vars["korp_sem_cofre_reinicio_kv"],
                     "korp_kv_batch_result": {"results": resultados}}
        env = dict(os.environ, PATH=self.path, ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="false",
                   ANSIBLE_INVENTORY_UNPARSED_WARNING="false", ANSIBLE_RETRY_FILES_ENABLED="false", HOME=self.dir)
        p = subprocess.run(["ansible-playbook", "-i", "localhost,", "play.yml", "-e", json.dumps(variaveis)],
                           cwd=self.dir, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        if not os.path.exists(self.chamadas):
            return []
        with open(self.chamadas) as f:
            return f.read().split("\n")[:-1]

    def test_kv_alterado_reinicia_uma_vez(self):
        chamadas = self.rodar([{"key": "Viasoft.WelcomePage.Dashboard", "action": "updated"},
                               {"key": "Viasoft.Outro", "action": "updated"}])
        self.assertEqual(len(chamadas), 2, chamadas)
        self.assertIn("ps", chamadas[0])
        self.assertIn("Viasoft.WelcomePage.Dashboard-", chamadas[0])
        self.assertEqual(chamadas[1], "restart id-welcome")

    def test_kv_igual_nao_reinicia(self):
        self.assertEqual(self.rodar([{"key": "Viasoft.WelcomePage.Dashboard", "action": "unchanged"}]), [])

    def test_kv_criado_nao_reinicia(self):
        # KV criado junto com o serviço: o container sobe depois e já o lê
        self.assertEqual(self.rodar([{"key": "Viasoft.WelcomePage.Dashboard", "action": "created"}]), [])

    def test_sem_a_flag_nao_reinicia(self):
        self.assertEqual(self.rodar([{"key": "Viasoft.WelcomePage.Dashboard", "action": "updated"}],
                                    sem_cofre=False), [])


if __name__ == "__main__":
    unittest.main()
