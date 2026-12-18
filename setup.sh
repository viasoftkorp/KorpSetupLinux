#!/bin/bash

create_random_string() {
  local l=15
  [ -n "$1" ] && l=$1
  [ -n "$2" ] && l=$(shuf --random-source=/dev/urandom -i $1-$2 -n 1)
  tr -dc A-Za-z0-9 < /dev/urandom | head -c ${l} | xargs
}

# Leitura de parâmetros passados para o script
# parametros esperados:
#   token="<token>"             - OBRIGATÓRIO
#   disk="<sdx>"                - OBRIGATÓRIO durante instalação caso haja mais de um disco livre
#   branch_name="<branch_name>" - OPCIONAL, caso não sejá passado, receberá 'master'
#   gateway_url="<gateway_url>" - OPCIONAL, caso não sejá passado, receberá "https://gateway.korp.com.br"
#   custom_tags="<tag1,tag2>"   - OPCIONAL, caso não sejá passada, as tags "default-setup,install" serão usadas
#     (uma tag que não existe nos playbooks interrompe o setup com o código 17, antes de qualquer alteração)
#   apps="<apps1,apps2>"        - OPCIONAL
#     caso 'custom_tags' seja ['install', 'install-only', 'default-setup'], será utilizado para definir os aplicativos que serão instalados
#     caso 'custom_tags' seja ['install-versioned-only'], define explicitamente os AppIds versionados a instalar
#     caso 'custom_tags' seja ['remove-apps'], será utilizado para definir os aplicativos que serão desinstalados
#   custom_tags=update-versioned - Atualiza somente os AppIds versionados registrados para a versão corrente
#   custom_tags=install-versioned-only - Instala somente os composes versionados dos AppIds informados em apps
#     (AppId ainda não instalado em nenhuma versão: cadastra também KVs, clientes OAuth e bancos dos serviços
#     versionados; dependências e serviços não versionados/exclusivos não são instalados por este fluxo)
#   remove_versioned=<bool>     - OBRIGATÓRIO caso 'custom_tags' seja ['remove-apps'] - padrão, false
#   remove_unversioned=<bool>   - OBRIGATÓRIO caso 'custom_tags' seja ['remove-apps'] - padrão, false
#   removed_version="2022.1.0"  - OBRIGATÓRIO caso 'custom_tags' seja ['remove-apps', 'uninstall-version']
#   skip_salt_test=<bool> - OPCIONAL, padrão false
#   should_update_rabbitmq=<bool> - OPCIONAL, padrão false
#   fast_path=<bool> - OPCIONAL, padrão true - false executa as tarefas originais por serviço (sem as otimizações de desempenho)
#   progress=<bool> - OPCIONAL, padrão true - executa o playbook principal em segundo plano e mostra o andamento
#     numa tela (Ctrl+C fecha só a tela; para voltar: sudo korp-setup-acompanhar; para interromper:
#     sudo systemctl stop korp-setup). O log completo continua em /etc/korp/ansible/logs. O setup não é
#     interrompido se a sessão SSH cair. false executa o playbook nesta sessão, como antes.
#   prefetch=<bool> - OPCIONAL, padrão true - baixa em segundo plano, desde o início, as imagens dos composes que o setup vai subir; false desliga
#   sem_cofre=<bool> - OPCIONAL, padrão false - atualização sem o cofre da nuvem (vault manager): os segredos vêm do próprio
#     servidor (Consul) e o login no Docker Hub, da rota onpremise-credentials. Só vale com custom_tags=update ou update-only
#     (outra tag interrompe o setup com o código 18, antes de qualquer alteração)
#
##### variaveis salvas no inventário:
#   db_suffix="<db_suffix>" - OPCIONAL, sufixo utilizado na criação dos bancos e nas ConnectionStrings do Consul KV
## Certificados
#   cert_type="<cert_type>"                         - OPCIONAL - pode ter os valores: [selfsigned, custom, certbot]
#   custom_cert_has_pass=false                      - OBRIGATÓRIO caso cert_type==custom - caso true, o diretório 'custom_cert_path' deve conter o arquivo cert.pass
#   custom_cert_path="<certs_path>"                 - OBRIGATÓRIO caso cert_type==custom - Diretório contendo os arquivos cert.crt, cert.key, cert.pass
#   certbot_email="<certbot_email>"   - OBRIGATÓRIO caso cert_type==certbot - Email em que o LetsEncrypt irá enviar notificações
## DNSs
#   dns_api="<dns.domain>"      - OPCIONAL
#   dns_cdn="<dns.domain>"      - OPCIONAL
#   dns_frontend="<dns.domain>" - OPCIONAL
#   dns_api_gateway="<dns.domain>" - OPCIONAL
#   configure_api_gateway_dns=<bool> - OPCIONAL, padrão false - Caso true obriga a configuração de dns_api_gateway no inventário
## HTTPS
#   https_port="<port>" - OPCIONAL - porta usada para conectar ao portal local por https, padrão '443'
#   http_use_secure_only_tls_protocols=<bool> - OPCIONAL, padrão false - Restringe o Nginx a TLSv1.2 e TLSv1.3
## Proxy reverso
#   external_reverse_proxy=<bool> - OPCIONAL - Habilita o proxy reverso para ser feito fora do servidor de Linux
## Porta Postgres
# expose_postgres=<bool> - OPCIONAL - Expõe banco para fora da rede docker (5432:5432) - padrão false
## Consul
# consul_basic_auth=<bool> - OPCIONAL - padrão false - Com true, o acesso ao Consul de fora do servidor (porta 8500:
#   serviços Delphi, UI) passa pelo nginx e exige o tenant do servidor como usuário e senha. Com false, a 8500 fica
#   aberta sem autenticação. O valor fica salvo no inventário; só muda quando o parâmetro for passado de novo.

apps=""; docker_account=""; ansible_tags="";
gateway_url="https://gateway.korp.com.br"
branch_name="master";
remove_versioned=false; remove_unversioned=false; removed_version="";
docker_image_suffix="";
db_suffix="";
dns_api=""; dns_frontend=""; dns_cdn=""; dns_api_gateway="";
https_port="";
http_use_secure_only_tls_protocols="";
cert_type=""; custom_cert_has_pass=""; custom_cert_path=""; certbot_email="";
skip_salt_test=false;
fast_path=true;
prefetch=true;
sem_cofre=false;

# ansible-core mínimo: o setup instala a versão mais recente de community.docker, que exige 2.17
korp_min_ansible_core="2.17"

# modo de acompanhamento (progress=true)
progress=true;
korp_progress_dir=/etc/korp/ansible/progress
korp_progress_unit=korp-setup

ini_file_path="./setup_config.ini"


if test -f $ini_file_path;
then
    apps=$(sed -nr "/^\[OPTIONS\]/ { :l /^apps[ ]*=/ { s/.*=[ ]*//; p; q;}; n; b l;}" $ini_file_path)
    docker_account=$(sed -nr "/^\[OPTIONS\]/ { :l /^docker_account[ ]*=/ { s/.*=[ ]*//; p; q;}; n; b l;}" $ini_file_path)  
    docker_image_suffix=$(sed -nr "/^\[OPTIONS\]/ { :l /^docker_image_suffix[ ]*=/ { s/.*=[ ]*//; p; q;}; n; b l;}" $ini_file_path)  
    dns_api=$(sed -nr "/^\[OPTIONS\]/ { :l /^dns_api[ ]*=/ { s/.*=[ ]*//; p; q;}; n; b l;}" $ini_file_path)
    dns_frontend=$(sed -nr "/^\[OPTIONS\]/ { :l /^dns_frontend[ ]*=/ { s/.*=[ ]*//; p; q;}; n; b l;}" $ini_file_path)
    dns_cdn=$(sed -nr "/^\[OPTIONS\]/ { :l /^dns_cdn[ ]*=/ { s/.*=[ ]*//; p; q;}; n; b l;}" $ini_file_path)
    dns_api_gateway=$(sed -nr "/^\[OPTIONS\]/ { :l /^dns_api_gateway[ ]*=/ { s/.*=[ ]*//; p; q;}; n; b l;}" $ini_file_path)

    db_suffix=$(sed -nr "/^\[OPTIONS\]/ { :l /^db_suffix[ ]*=/ { s/.*=[ ]*//; p; q;}; n; b l;}" $ini_file_path)
    custom_cert=$(sed -nr "/^\[OPTIONS\]/ { :l /^custom_cert[ ]*=/ { s/.*=[ ]*//; p; q;}; n; b l;}" $ini_file_path)
    custom_cert_has_pass=$(sed -nr "/^\[OPTIONS\]/ { :l /^custom_cert_has_pass[ ]*=/ { s/.*=[ ]*//; p; q;}; n; b l;}" $ini_file_path)
    custom_cert_path=$(sed -nr "/^\[OPTIONS\]/ { :l /^custom_cert_path[ ]*=/ { s/.*=[ ]*//; p; q;}; n; b l;}" $ini_file_path)

    echo "$(tput setaf 3)Os seguintes apps foram encontrados no aquivo de configuração:$(tput setaf 7)"
    echo "$apps"

else
    echo "$(tput setaf 3)Arquivo de configuração não encontrado ($ini_file_path).$(tput setaf 7)"
    echo "$(tput setaf 3)Sem ele, a instalação usa os aplicativos do parâmetro 'apps' ou, sem 'apps', os licenciados (além dos apps padrões).$(tput setaf 7)"
    read -e -p "Precione 'enter' para continuar sem o arquivo de configuração, ou digite 'n' para sair: " resp
    if [ "$resp" != "" ]; then
      exit 0
    fi
fi
    
for ARGUMENT in "$@"
do
   KEY=$(echo $ARGUMENT | cut -f1 -d=)

   KEY_LENGTH=${#KEY}
   VALUE="${ARGUMENT:$KEY_LENGTH+1}"

   export "$KEY"="$VALUE"
done

# Tempo que o Ansible espera o sudo responder (become). O padrão do Ansible (10 s) estoura em servidor sobrecarregado
# (ex.: sem memória livre) e a tarefa falha com "timeout waiting for privilege escalation password prompt".
# Vale para todos os playbooks (o modo de acompanhamento leva as variáveis ANSIBLE_* no run.env).
export ANSIBLE_TIMEOUT="${ANSIBLE_TIMEOUT:-30}"

# fast_path vazio (ex.: "fast_path=") mantém o padrão
if [ "$fast_path" == "" ];
then
   fast_path=true
fi

# progress e prefetch só desligam com "false" (maiúsculas ou minúsculas); outro valor ou vazio (ex.: "prefetch=")
# mantém o padrão, ligado
if [ "${progress,,}" == "false" ]; then progress=false; else progress=true; fi
if [ "${prefetch,,}" == "false" ]; then prefetch=false; else prefetch=true; fi

# sem_cofre só liga com "true" (maiúsculas ou minúsculas); outro valor ou vazio mantém o padrão, desligado
if [ "${sem_cofre,,}" == "true" ]; then sem_cofre=true; else sem_cofre=false; fi

# Um setup em segundo plano usa /tmp/KorpSetupLinux até terminar: nenhum outro setup pode começar antes disso
korp_running_pid=""
if sudo test -f "$korp_progress_dir/status.json"; then
    korp_running_pid=$(sudo python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print(d.get('runner_pid','') if d.get('state')=='running' else '')" "$korp_progress_dir/status.json" 2>/dev/null)
fi
if { [ -n "$korp_running_pid" ] && sudo kill -0 "$korp_running_pid" 2>/dev/null; } || systemctl is-active --quiet "$korp_progress_unit" 2>/dev/null;
then
    echo "$(tput setaf 1)Já existe um setup em execução em segundo plano. Acompanhe com: sudo korp-setup-acompanhar$(tput setaf 7)"
    exit 15
fi

if [ "$custom_tags" == "" ];
then   
   ansible_tags="default-setup,install"
else      
   ansible_tags=$custom_tags
fi

# Com sem_cofre=true, só a atualização roda: instalação e remoção dependem de segredos que só o cofre tem
if [ "$sem_cofre" == "true" ] && [ "$ansible_tags" != "update" ] && [ "$ansible_tags" != "update-only" ];
then
    echo "$(tput setaf 1)sem_cofre=true só vale para custom_tags=update ou update-only (recebido: '$ansible_tags').$(tput setaf 7)"
    exit 18
fi

# Validação de gateway_url
if [ "$gateway_url" == "" ];
then
    gateway_url = "https://gateway.korp.com.br"
else
   gateway_url=${gateway_url%/}
fi

# Validação de token

if [ "$token" == "" ];
then
    echo "$(tput setaf 1)O token não foi passado como parâmetro. Utilize 'token=\"<token>\".$(tput setaf 7)"
    exit 08
else
    status_code=$(curl -X GET -o /dev/null --silent "$gateway_url/TenantManagement/server-deploy/token/$token" --write-out '%{http_code}\n')
    
    if [ "$status_code" != "200" ];
    then
        echo "$(tput setaf 1)O token passado não é válido. Status Code: $status_code.$(tput setaf 7)"
        exit 09
    fi
fi

# Atualização de repositório, instalação de dependencias, instalação de ansible e git
echo Instalando Ansible e Git

ansible_core_version() {
    ansible --version 2>/dev/null | sed -nE '1s/.*core ([0-9]+(\.[0-9]+)+).*/\1/p'
}
version_at_least() {  # $1 >= $2
    [ -n "$1" ] && [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -1)" == "$2" ]
}
ansible_ready() {
    command -v git > /dev/null && version_at_least "$(ansible_core_version)" "$korp_min_ansible_core"
}

# O PPA já configurado dispensa o add-apt-repository, que consulta a API do Launchpad (api.launchpad.net)
if grep -Rqs "ppa.launchpad\(content\)\?.net/ansible/ansible" /etc/apt/sources.list /etc/apt/sources.list.d/;
then
    echo "PPA do Ansible já configurado; atualizando a lista de pacotes."
    sudo apt-get update
    apt_source_rc=$?
else
    # caso o comando falhe, checar 'https://askubuntu.com/questions/1123177/sudo-add-apt-repository-hangs'
    for attempt in 1 2 3;
    do
        sudo add-apt-repository --yes --update ppa:ansible/ansible
        apt_source_rc=$?
        [ $apt_source_rc == 0 ] && break
        [ $attempt -lt 3 ] && echo "$(tput setaf 3)Falha ao adicionar o PPA do Ansible (tentativa $attempt de 3); nova tentativa em $((attempt * 15))s.$(tput setaf 7)" && sleep $((attempt * 15))
    done
fi
# ansible-core explícito: o pacote ansible do PPA depende de ansible-core sem versão mínima, então um core antigo
# já instalado (ex.: 2.13 de uma instalação anterior do PPA) não seria atualizado só com 'apt install ansible'
sudo apt install git ansible ansible-core --yes
apt_install_rc=$?

if ! ansible_ready;
then
    if [ "$apt_source_rc" != 0 ];
    then
        echo "$(tput setaf 1)Erro ao configurar o PPA do Ansible (ppa:ansible/ansible).$(tput setaf 7)"
    elif [ "$apt_install_rc" != 0 ];
    then
        echo "$(tput setaf 1)Erro 'sudo apt install git ansible ansible-core --yes'.$(tput setaf 7)"
    fi
    korp_installed_core=$(ansible_core_version)
    echo "$(tput setaf 1)O setup precisa de git e ansible-core $korp_min_ansible_core ou mais novo; instalado: ansible-core ${korp_installed_core:-nenhum}.$(tput setaf 7)"
    if apt-mark showhold 2>/dev/null | grep -qx "ansible-core";
    then
        echo "$(tput setaf 1)O pacote ansible-core está retido (apt-mark hold). Para liberar: sudo apt-mark unhold ansible-core$(tput setaf 7)"
    elif [ "$apt_source_rc" != 0 ] || [ "$apt_install_rc" != 0 ];
    then
        echo "$(tput setaf 1)Verifique o acesso HTTPS a api.launchpad.net, ppa.launchpadcontent.net e galaxy.ansible.com.$(tput setaf 7)"
    else
        # o apt terminou sem erro: o ansible usado não é o do apt atualizado (outra instalação, pacote retido, etc.)
        echo "$(tput setaf 1)O apt terminou sem erro, mas o ansible encontrado ($(command -v ansible || echo nenhum)) é ansible-core ${korp_installed_core:-?}; pacote ansible-core do apt: $(dpkg-query -W -f='${Version}' ansible-core 2>/dev/null || echo 'não instalado'). Verifique se há outra instalação do Ansible (pip) ou pacote retido (apt-mark showhold).$(tput setaf 7)"
    fi
    [ "$apt_source_rc" != 0 ] && exit 12
    exit 13
fi
if [ "$apt_source_rc" != 0 ] || [ "$apt_install_rc" != 0 ];
then
    echo "$(tput setaf 3)Não foi possível atualizar o Ansible pela rede; seguindo com o já instalado (ansible-core $(ansible_core_version)).$(tput setaf 7)"
fi

sudo rm -rf /tmp/KorpSetupLinux

git clone -b $branch_name --depth=1 --single-branch https://github.com/viasoftkorp/KorpSetupLinux.git /tmp/KorpSetupLinux

# Uma tag inexistente (ex.: update_versioned) não é erro para o Ansible: ele rodaria só as tarefas 'always' e
# terminaria com sucesso sem fazer nada. Para aqui, antes de qualquer alteração no servidor.
korp_tags_msg=$(python3 /tmp/KorpSetupLinux/scripts/korp_setup_tags.py /tmp/KorpSetupLinux "$ansible_tags")
if [ $? == 3 ];
then
    echo "$(tput setaf 1)$korp_tags_msg$(tput setaf 7)"
    echo "$(tput setaf 1)Tags válidas: veja o cabeçalho do setup.sh (custom_tags).$(tput setaf 7)"
    exit 17
fi

# Configuração de disco segundário, que será mondado em /etc/korp

if [ "$disk" != "" ];
then
    ansible-playbook /tmp/KorpSetupLinux/disk-playbook.yml --limit localhost --extra-vars "korp_disk=$disk"
    if [ $? != 0 ]
    then
        echo "$(tput setaf 1)Erro durante a execução do playbook 'disk-playbook.yml'.$(tput setaf 7)"
        exit 07
    fi
else
    ansible-playbook /tmp/KorpSetupLinux/disk-playbook.yml --limit localhost
    if [ $? != 0 ]
    then
        echo "$(tput setaf 1)Erro durante a execução do playbook 'disk-playbook.yml'.$(tput setaf 7)"
        exit 07
    fi
fi

# Entrará nesse 'if' caso o arquivo de inventário não exista
if ! sudo test -f /etc/korp/ansible/inventory.yml;
then
    # Cria e diretórios que serão usados depois
    sudo mkdir -p /etc/korp/ansible/
    # Criação de senha aleatória usada pelo ansible-vault
    echo $(create_random_string) | sudo tee /etc/korp/ansible/.vault_key > /dev/null
    sudo chown root:root /etc/korp/ansible/.vault_key  
    # Altera a permissão de .vault_key
    sudo chmod 444 /etc/korp/ansible/.vault_key
    # Cria inventory.yml
    sudo touch /etc/korp/ansible/inventory.yml 
    # Corrige a permição dos arquivos
    sudo chmod 644 /etc/korp/ansible/inventory.yml
    # Configuração de '/etc/ansible/ansible.cfg' para apontar o inventário para '/etc/korp/ansible/inventory.yml'
    echo """  
    [defaults]
    inventory = /etc/korp/ansible/inventory.yml
    """ | sudo tee /etc/ansible/ansible.cfg > /dev/null
    # Encripta 'inventory.yml' com ansible-vault
    sudo ansible-vault encrypt /etc/korp/ansible/inventory.yml --vault-id /etc/korp/ansible/.vault_key
    sudo chmod 644 /etc/korp/ansible/inventory.yml
    sudo mkdir -p /etc/korp/ansible/logs/
fi

cat > /tmp/vars.json <<EOF
{
  "token": "$token",
  "gateway_url": "$gateway_url",
  "db_suffix": "$db_suffix",
  "custom_setup_info": {
    "cert": {
      "cert_type": "$cert_type",
      "custom_cert_has_pass": "$custom_cert_has_pass",
      "custom_cert_path": "$custom_cert_path",
      "certbot_email": "$certbot_email"
    },
    "dns": {
      "api": "$dns_api",
      "frontend": "$dns_frontend",
      "cdn": "$dns_cdn",
      "api_gateway": "$dns_api_gateway"
    },
    "configure_api_gateway_dns": "$configure_api_gateway_dns",
    "https_port": "$https_port",
    "http_use_secure_only_tls_protocols": "$http_use_secure_only_tls_protocols",
    "external_reverse_proxy": "$external_reverse_proxy",
    "use_servergc": "$use_servergc",
    "expose_postgres": "$expose_postgres",
    "consul_basic_auth": "$consul_basic_auth"
  }
}
EOF

ansible-playbook /tmp/KorpSetupLinux/inventory-playbook.yml \
  --vault-id /etc/korp/ansible/.vault_key \
  --extra-vars "@/tmp/vars.json"


if [ $? != 0 ]
then
    echo "$(tput setaf 1)Erro durante a execução do playbook 'inventory-playbook.yml'.$(tput setaf 7)"
    exit 14
fi

# Encripta 'inventory.yml' com ansible-vault visto que essa operação não pode ser feita no playbook
sudo ansible-vault encrypt /etc/korp/ansible/inventory.yml --vault-id /etc/korp/ansible/.vault_key
sudo chmod 644 /etc/korp/ansible/inventory.yml

# fixado para evitar problema do docker (https://github.com/ansible-collections/community.docker/blob/main/CHANGELOG.md#v3103)
sudo ansible-galaxy collection install 'community.docker:>=3.10.3' -p /usr/lib/python3/dist-packages/ansible_collections --force

sudo mkdir -p /etc/korp/ansible/logs/

korp_extra_vars='{
    "token": "'$token'",
    "gateway_url": "'$gateway_url'",
    "customs": {
      "docker_account": "'$docker_account'",
      "docker_image_suffix": "'$docker_image_suffix'",
      "remove_versioned": '$remove_versioned',
      "remove_unversioned": '$remove_unversioned'
    },
    "apps":['$apps'],
    "removed_version": "'$removed_version'",
    "skip_salt_test": '$skip_salt_test',
    "should_update_rabbitmq": '$should_update_rabbitmq',
    "korp_setup_fast_path": '$fast_path',
    "korp_image_prefetch": '$prefetch',
    "korp_sem_cofre": '$sem_cofre'
  }'

# Modo de acompanhamento: o playbook principal roda em segundo plano (systemd-run, ou setsid sem systemd)
# e esta sessão mostra o andamento. O resultado, o log e a limpeza ficam a cargo de korp_setup_runner.py.
if [ "$progress" == "true" ];
then
    korp_run_id=$(date '+%Y-%m-%d_%H-%M-%S')
    korp_scripts=/tmp/KorpSetupLinux/scripts/acompanhamento
    sudo mkdir -p "$korp_progress_dir" && sudo chmod 700 "$korp_progress_dir"
    sudo install -m 0755 "$korp_scripts/korp-setup-acompanhar" /usr/local/bin/korp-setup-acompanhar
    sudo install -m 0644 "$korp_scripts/korp_setup_runner.py" "$korp_progress_dir/korp_setup_runner.py"
    printf '%s\n' "$korp_extra_vars" | sudo tee "$korp_progress_dir/extra-vars.yml" > /dev/null
    env | grep '^ANSIBLE_' | sudo tee "$korp_progress_dir/run.env" > /dev/null
    sudo chmod 600 "$korp_progress_dir/extra-vars.yml" "$korp_progress_dir/run.env"

    korp_runner=(/usr/bin/python3 "$korp_progress_dir/korp_setup_runner.py"
        --status "$korp_progress_dir/status.json" --history "$korp_progress_dir/history.jsonl"
        --log "/etc/korp/ansible/logs/ansible_output_${korp_run_id}.log" --run-id "$korp_run_id"
        --env-file "$korp_progress_dir/run.env" --callback-dir /tmp/KorpSetupLinux/callback_plugins
        --meta "tags=$ansible_tags" --meta "branch=$branch_name"
        --cleanup /tmp/KorpSetupLinux --cleanup "$korp_progress_dir/extra-vars.yml" --cleanup "$korp_progress_dir/run.env"
        -- "$(command -v ansible-playbook)" /tmp/KorpSetupLinux/bootstrap-playbook.yml
        --limit localhost --vault-id /etc/korp/ansible/.vault_key --tags="$ansible_tags"
        --extra-vars "@$korp_progress_dir/extra-vars.yml")

    if [ -d /run/systemd/system ] && command -v systemd-run > /dev/null;
    then
        sudo systemd-run --unit="$korp_progress_unit" --collect --quiet --working-directory="$PWD" "${korp_runner[@]}"
    else
        sudo setsid --fork "${korp_runner[@]}" < /dev/null > /dev/null 2>&1
    fi
    if [ $? != 0 ];
    then
        echo "$(tput setaf 1)Não foi possível iniciar o setup em segundo plano.$(tput setaf 7)"
        exit 16
    fi

    sudo /usr/local/bin/korp-setup-acompanhar --run-id "$korp_run_id" --wait 60
    exit $?
fi

ansible-playbook /tmp/KorpSetupLinux/bootstrap-playbook.yml \
  $(sudo -nv 2> /dev/null; if [ $? -eq 1 ]; then echo "-K"; fi;) \
  --limit localhost \
  --vault-id /etc/korp/ansible/.vault_key \
  --tags=$ansible_tags \
  --extra-vars="$korp_extra_vars" | sudo tee "/etc/korp/ansible/logs/ansible_output_$(date '+%Y-%m-%d_%H-%M-%S').log"

# status do ansible-playbook (o $? seria o do tee)
ansible_rc=${PIPESTATUS[0]}

if [ "$ansible_rc" != 0 ]
then
    echo "$(tput setaf 1)Erro durante a execução do playbook 'main.yml'.$(tput setaf 7)"
    exit 11
fi

sudo rm -rf /tmp/KorpSetupLinux
