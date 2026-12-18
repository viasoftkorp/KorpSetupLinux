# -*- coding: utf-8 -*-
"""Segredos do setup sem o cofre da nuvem (sem_cofre=true).

Com o Vault da nuvem fora do ar, a atualização não consegue ler o pacote de segredos do vault manager
(server-deploy/secrets). Numa atualização o servidor já tem o que importa: os KVs dos serviços que já existem guardam os
próprios segredos e não são sobrescritos (o setup só sobrescreve as chaves das listas de sobrescrita), e o KV Global
guarda o MinIO e o OnPremiseAuth. Este filtro monta `services_secrets` com tudo o que os templates e as tarefas do
setup leem: o que tem fonte no servidor vem dela; o cliente OAuth do Viasoft.WelcomePage.Dashboard
(CheckEnvironmentAuthorization) vem da rota onpremise-credentials do vault manager; o resto vira SENTINELA, que o aviso do fim do setup procura nos KVs
criados por esta execução (ver korp_sem_cofre_pendentes).
"""
import copy
import json
import secrets

SENTINELA = "SEM_COFRE_PENDENTE"

_S = SENTINELA
# Todas as chaves de services_secrets que o setup lê (tests/unit/test_korp_sem_cofre.py confere contra o repositório)
_ESQUELETO = {
    "Global": {
        "ApiWebKey": _S, "KorpRegisterApiKey": _S, "GatewayFrontendUrl": _S, "GatewayCdnUrl": _S,
        "MinioConfigGateway": {"EndPoint": _S, "useSSL": "false"},
    },
    "Korp.Legacy.Authentication": {"ClientId": _S, "ClientSecret": _S},
    "Others": {
        "ACBr": {"ClientId": _S, "ClientSecret": _S},
        "CustomOauthClients": {"Octopus.APS": _S, "Viasoft.IntegracaoPropostaComercialWeb": _S},
        "DNSs": {"api": _S, "frontend": _S, "cdn": _S},
        "Docker": {"Account": _S, "AccessToken": "", "ImageSuffix": ""},
        "WatchTower": {"ApiToken": _S, "WebHooks": {"MsTeams": ""}},
        "Zabbix": {"PSK": {"Identity": _S, "Key": _S}, "ServerAdress": _S},
    },
    "Viasoft.Approval": {
        "FirebaseMessaging": {
            "ChannelId": _S, "ProjectId": _S, "SenderID": _S,
            "GoogleCredential": {
                "type": _S, "project_id": _S, "private_key_id": _S, "private_key": _S, "client_email": _S,
                "client_id": _S, "auth_uri": _S, "token_uri": _S, "auth_provider_x509_cert_url": _S,
                "client_x509_cert_url": _S,
            },
        },
    },
    "Viasoft.ELT": {"AppRise": {"TeamsWebHookUrl": _S}, "ClientSecret": _S},
    "Viasoft.Faturamento.NotaFiscal.Core": {"NuvemFiscalEmissorNFe": {"Secret": _S}},
    "Viasoft.Legacy.Authentication": {"ClientId": _S, "ClientSecret": _S},
    "Viasoft.Legacy.Authorization": {"ClientId": _S, "ClientSecret": _S},
    "Viasoft.Legacy.TenantManagement": {"ClientId": _S, "ClientSecret": _S},
    "Viasoft.Legacy.UserProfile": {"ClientId": _S, "ClientSecret": _S},
    "Viasoft.TenantManagement": {"DatabaseVersionUpdateClientId": _S, "DatabaseVersionUpdateClientSecret": _S},
    "Viasoft.WelcomePage.Dashboard": {"CheckEnvironmentAuthorization": {"Client": _S, "Secret": _S}},
}


def _como_dict(valor):
    if isinstance(valor, dict):
        return valor
    if isinstance(valor, str) and valor.strip():
        try:
            valor = json.loads(valor)
        except ValueError:
            return {}
        return valor if isinstance(valor, dict) else {}
    return {}


def _texto(valor):
    return valor if isinstance(valor, str) and valor != "" else SENTINELA


def _booleano_json(valor):
    """O global.json.j2 escreve useSSL sem aspas: o valor precisa ser o literal JSON ("true"/"false")."""
    if isinstance(valor, bool):
        return "true" if valor else "false"
    return "true" if str(valor).strip().lower() in ("true", "1", "yes") else "false"


def _env(lista, nome):
    prefixo = nome + "="
    for item in lista or []:
        if isinstance(item, str) and item.startswith(prefixo):
            return item[len(prefixo):]
    return None


def korp_sem_cofre_secrets(global_kv, watchtower_env, dns, docker_account, credenciais=None):
    """Monta services_secrets e as configurações de MinIO e OnPremiseAuth a partir do servidor.

    global_kv: KV Global do Consul (dict, texto JSON ou vazio); watchtower_env: Config.Env do container watchtower
    (lista "NOME=valor") ou None; dns: dns do inventário (api, frontend, cdn); docker_account: conta Docker padrão;
    credenciais: resposta da rota onpremise-credentials (account, accessToken, checkEnvironmentAuthorization) ou None.
    """
    g = _como_dict(global_kv)
    minio = g.get("MinioConfigGateway") if isinstance(g.get("MinioConfigGateway"), dict) else {}
    onpremise = g.get("OnPremiseAuth") if isinstance(g.get("OnPremiseAuth"), dict) else {}
    dns = dns if isinstance(dns, dict) else {}

    segredos = copy.deepcopy(_ESQUELETO)
    glob = segredos["Global"]
    for chave in ("ApiWebKey", "KorpRegisterApiKey", "GatewayFrontendUrl", "GatewayCdnUrl"):
        glob[chave] = _texto(g.get(chave))
    glob["MinioConfigGateway"] = {"EndPoint": _texto(minio.get("EndPoint")),
                                  "useSSL": _booleano_json(minio.get("useSSL", False))}

    outros = segredos["Others"]
    outros["Docker"]["Account"] = docker_account
    outros["DNSs"] = {chave: _texto(dns.get(chave)) for chave in ("api", "frontend", "cdn")}
    outros["WatchTower"] = {
        "ApiToken": _env(watchtower_env, "WATCHTOWER_HTTP_API_TOKEN") or secrets.token_urlsafe(32),
        "WebHooks": {"MsTeams": _env(watchtower_env, "WATCHTOWER_NOTIFICATION_MSTEAMS_HOOK_URL") or ""},
    }

    check = _como_dict(credenciais).get("checkEnvironmentAuthorization")
    check = check if isinstance(check, dict) else {}
    if _texto(check.get("client")) != SENTINELA and _texto(check.get("secret")) != SENTINELA:
        segredos["Viasoft.WelcomePage.Dashboard"]["CheckEnvironmentAuthorization"] = {
            "Client": check["client"], "Secret": check["secret"]}

    return {
        "services_secrets": segredos,
        "minio_gateway_config": {"AccessKey": _texto(minio.get("AccessKeyID")),
                                 "SecretKey": _texto(minio.get("SecretAccessKey"))},
        "onpremise_auth_config": {"ClientId": _texto(onpremise.get("ClientId")),
                                  "ClientSecret": _texto(onpremise.get("ClientSecret"))},
    }


def korp_sem_cofre_pendentes(render_results, batch_results):
    """Serviços cujo KV foi criado agora (ação created no lote) com a sentinela no lugar de algum segredo, ou cujo KV
    já existia e ficou sem uma chave de segredo (pending_keys).

    render_results: korp_kv_render.results de add_services_batch.yml (korp_svc, ansible_facts.korp_rendered_kv);
    batch_results: korp_kv_batch_result.results ({key, action}). KV que já existia guarda os próprios segredos.
    """
    criados = {r.get("key") for r in batch_results or [] if r.get("action") == "created"}
    # KV que já existia e ficou sem uma chave de segredo (pending_keys do korp_consul_kv_batch)
    incompletos = {r.get("key") for r in batch_results or [] if r.get("pending_keys")}
    pendentes = []
    for resultado in render_results or []:
        servico = resultado.get("korp_svc")
        kv = (resultado.get("ansible_facts") or {}).get("korp_rendered_kv")
        if servico in incompletos:
            pendentes.append(servico)
            continue
        if servico not in criados or kv is None:
            continue
        texto = kv if isinstance(kv, str) else json.dumps(kv)
        if SENTINELA in texto:
            pendentes.append(servico)
    return pendentes


class FilterModule(object):
    def filters(self):
        return {"korp_sem_cofre_secrets": korp_sem_cofre_secrets,
                "korp_sem_cofre_pendentes": korp_sem_cofre_pendentes}
