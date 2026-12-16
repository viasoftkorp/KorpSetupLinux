"""Flag sem_cofre do setup.sh: atualização para a 2025.1 sem o vault manager (cofre da nuvem indisponível).

Só sem_cofre=true (maiúsculas ou minúsculas) liga; com ela, só custom_tags=update ou update-only são aceitos, e
qualquer outra tag para o setup com o código 18 antes de qualquer alteração. A flag vai para o Ansible como a
variável extra korp_sem_cofre. Executa no bash os trechos reais do setup.sh.
"""
import json
import os
import re
import subprocess
import unittest

from _loader import REPO


def _setup_sh():
    with open(os.path.join(REPO, "setup.sh")) as f:
        return f.read()


def trechos(final):
    s = _setup_sh()
    padroes = re.findall(r"^(?:sem_cofre|remove_versioned|prefetch|fast_path)=\w+;.*$", s, re.M)
    argumentos = re.search(r'^for ARGUMENT in "\$@"\n.*?^done$', s, re.M | re.S).group(0)
    normalizacao = re.search(r"^# sem_cofre só liga.*?(?=^\n)", s, re.M | re.S).group(0)
    tags = re.search(r'^if \[ "\$custom_tags" == "" \];\n.*?^fi$', s, re.M | re.S).group(0)
    validacao = re.search(r"^# Com sem_cofre=true.*?^fi$", s, re.M | re.S).group(0)
    return "\n".join(padroes + [argumentos, normalizacao, tags, validacao, final])


def extra_vars():
    return re.search(r"^korp_extra_vars='\{.*?^  \}'$", _setup_sh(), re.M | re.S).group(0)


class SetupShSemCofreTest(unittest.TestCase):
    def rodar(self, *args, final='echo "$sem_cofre"'):
        return subprocess.run(["bash", "-c", trechos(final), "setup.sh", *args], capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"], "TERM": "dumb"}, timeout=30)

    def valor(self, *args):
        p = self.rodar("custom_tags=update", *args)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout.split()[-1]

    def test_desligada_por_padrao(self):
        self.assertEqual(self.valor(), "false")
        for arg in ("sem_cofre=", "sem_cofre=sim", "sem_cofre=1", "sem_cofre=false"):
            with self.subTest(arg):
                self.assertEqual(self.valor(arg), "false")

    def test_true_liga(self):
        for arg in ("sem_cofre=true", "sem_cofre=TRUE", "sem_cofre=True"):
            with self.subTest(arg):
                self.assertEqual(self.valor(arg), "true")

    def test_tags_aceitas(self):
        for tags in ("custom_tags=update", "custom_tags=update-only"):
            with self.subTest(tags):
                p = self.rodar("sem_cofre=true", tags)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_outras_tags_param(self):
        for args in (("custom_tags=install",), (), ("custom_tags=update,install",),
                     ("custom_tags=update-versioned",), ("custom_tags=remove-apps",)):
            with self.subTest(args):
                p = self.rodar("sem_cofre=true", *args)
                self.assertEqual(p.returncode, 18, p.stdout + p.stderr)
                self.assertIn("sem_cofre", p.stdout)

    def test_sem_flag_nao_valida_tags(self):
        for args in (("custom_tags=install",), ()):
            with self.subTest(args):
                p = self.rodar(*args)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_extra_vars(self):
        final = "\n".join(['should_update_rabbitmq=false; skip_salt_test=false', extra_vars(),
                           'printf "%s" "$korp_extra_vars"'])
        for arg, esperado in (("sem_cofre=true", True), ("sem_cofre=nao", False)):
            with self.subTest(arg):
                p = self.rodar("custom_tags=update", arg, final=final)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIs(json.loads(p.stdout)["korp_sem_cofre"], esperado)


if __name__ == "__main__":
    unittest.main()
