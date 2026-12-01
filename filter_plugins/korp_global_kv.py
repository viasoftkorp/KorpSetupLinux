# -*- coding: utf-8 -*-
"""Filtros do KV Global (roles/infrastructure/tasks/main.yml)."""


def _origens(cors):
    return [o.strip() for o in (cors or "").split(",") if o.strip()]


def korp_global_cors(kv_atual, frontend_url):
    """CORS do KV Global depois de uma possível troca de domínio.

    Troca a origem do frontend antigo (FrontendUrl atual) pela nova, coloca a nova em primeiro se ela não estiver
    na lista e mantém as origens cadastradas à mão. O Viasoft.Core separa o CORS por vírgula e compara cada
    origem exatamente, sem os espaços. Sem mudança, devolve o valor atual como está.
    """
    kv_atual = kv_atual or {}
    atual = kv_atual.get("CORS") or ""
    origens = _origens(atual)
    if "*" in origens:
        return atual
    antigo = (kv_atual.get("FrontendUrl") or "").strip()
    novas = []
    for origem in origens:
        origem = frontend_url if antigo and origem == antigo else origem
        if origem not in novas:
            novas.append(origem)
    if frontend_url not in novas:
        novas.insert(0, frontend_url)
    return atual if novas == origens else ",".join(novas)


def korp_global_allowed_frontend_clients(kv_atual, obrigatorios):
    """AllowedFrontendClients do KV Global com os clientes de allowed_frontend_clients (group_vars/all).

    Acrescenta ao fim os clientes que faltam e mantém os cadastrados à mão. O Viasoft.Core separa a lista por vírgula,
    sem os espaços (HasScopeHandler). Sem cliente faltando, devolve o valor atual como está.
    """
    atual = (kv_atual or {}).get("AllowedFrontendClients") or ""
    if isinstance(obrigatorios, str):
        obrigatorios = _origens(obrigatorios)
    clientes = _origens(atual)
    faltando = []
    for cliente in obrigatorios or []:
        cliente = cliente.strip()
        if cliente and cliente not in clientes and cliente not in faltando:
            faltando.append(cliente)
    if not faltando:
        return atual
    novos = []
    for cliente in clientes + faltando:
        if cliente not in novos:
            novos.append(cliente)
    return ",".join(novos)


class FilterModule(object):
    def filters(self):
        return {"korp_global_cors": korp_global_cors,
                "korp_global_allowed_frontend_clients": korp_global_allowed_frontend_clients}
