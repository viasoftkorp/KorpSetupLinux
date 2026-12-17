#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Aviso ao operador como warning do Ansible.

Com progress=true a tela de acompanhamento (callback korp_progress) mostra só os warnings dos resultados, não as
mensagens de debug: um aviso que precisa ser lido no fim do setup vem por este módulo (roles/utils/tasks/aviso.yml).
"""
from ansible.module_utils.basic import AnsibleModule


def main():
    module = AnsibleModule(argument_spec=dict(msg=dict(type="str", required=True)), supports_check_mode=True)
    module.warn(module.params["msg"])
    module.exit_json(changed=False)


if __name__ == "__main__":
    main()
