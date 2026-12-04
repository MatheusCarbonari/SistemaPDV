# Sistema-PDV

Sistema de ponto de venda desenvolvido para operação local em açougues. A aplicação desktop organiza o atendimento do caixa, registra vendas comerciais internas e mantém catálogo, histórico e controles de acesso em SQLite.

> O projeto concluiu o Marco 2, mas ainda está em desenvolvimento. Ele não substitui sistemas fiscais e não está declarado pronto para produção ou homologado no equipamento do cliente.

## Funcionalidades implementadas

- Frente de Caixa com entrada central por etiqueta ou código manual.
- Produtos vendidos por peso ou unidade e lançamentos do tipo Diversos.
- Cálculos monetários em centavos e preservação de snapshots comerciais.
- Pagamentos múltiplos, inclusive modalidades repetidas e divisão exata em centavos.
- Confirmação e persistência idempotente de vendas.
- Histórico de vendas com itens, pagamentos e situação.
- Cancelamento integral com motivo e autorização administrativa pontual.
- Cadastro, edição, ativação e inativação de produtos.
- Categorias personalizáveis e histórico auditável de preços.
- Contas de Administrador e Caixa, login, troca de operador e permissões.
- Autorizações pontuais de uso único para operações críticas.
- Recuperação administrativa por códigos offline.
- Migração versionada do SQLite com backup verificado antes da atualização.
- Identificação offline da versão do aplicativo e da origem do build.
- Backup SQLite local validado e transporte externo configurável.

## Tecnologias

- Python
- PySide6 / Qt Widgets
- SQLite
- Pytest e pytest-qt

## Pré-requisitos

- Python 3.10 ou superior.
- Ambiente Windows para o uso operacional previsto pelo projeto.

As dependências Python estão declaradas em [`requirements.txt`](requirements.txt).

## Instalação

Execute os comandos a partir da raiz do repositório.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## Execução

```powershell
python main.py
```

No primeiro uso de um banco novo, a aplicação conduz a criação do Administrador inicial. O banco e seus backups são dados locais e não devem ser adicionados ao Git.

## Logs locais

A aplicação registra eventos técnicos em formato JSON Lines. No desenvolvimento
Windows, o destino padrão é
`%LOCALAPPDATA%\Sistema-PDV\logs\sistema-pdv.log`; ele pode ser substituído por
`SISTEMA_PDV_LOG_DIR`. Na instalação comercial, Produção e Homologação usam o
diretório `logs` de seus contextos sob `%PROGRAMDATA%`, sem aceitar esse
redirecionamento por variável de ambiente. Os
arquivos possuem rotação e não devem conter senhas, hashes, códigos de
recuperação, credenciais ou capacidades de autorização. Consulte a
[arquitetura-alvo](docs/ARQUITETURA_ALVO.md#logs-locais-t49) para a política
completa.

## Versão e origem do build

A fonte oficial da identificação do aplicativo é
`services/version_service.py`. A versão atual é `0.1.0` e não corresponde à
versão do schema SQLite. A opção **Sobre** da janela principal apresenta versão,
identificador do build e commit Git; valores ainda não incorporados aparecem
como `desconhecido`.

A inicialização não executa Git e funciona sem pasta `.git` ou internet. O
empacotamento T59 preenche build e commit somente em uma cópia temporária do
módulo; o arquivo-fonte permanece sem metadados artificiais.

## Build Windows

O build validado usa Python 3.14, PyInstaller em modo `onedir` e as versões
fixadas em `requirements-build.txt`. Em um ambiente Windows limpo de build:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-build.txt
.\scripts\build_windows.ps1
```

O resultado fica em `dist\windows\Sistema-PDV\`, com o executável
`Sistema-PDV.exe`; `dist\windows\build-report.json` registra build, commit e
SHA-256 do executável. Cada tentativa é preparada, auditada e testada sob um
diretório exclusivo de `build/`; `dist\windows` somente é substituído depois
dessas validações. Falhas anteriores à publicação preservam integralmente a
distribuição anterior. Essa troca protege apenas a saída local do build e não
é o mecanismo de atualização ou rollback do T60.

O roteiro resolve uma única vez o `python` ativo, exige Windows x64 e Python
3.14, confere as versões exatas de `requirements-build.txt` e executa
`pip check`. O `PYTHONPATH` herdado não participa da descoberta de módulos do
build. `SISTEMA_PDV_BUILD_ID` e `SISTEMA_PDV_COMMIT_GIT` podem
ser definidos antes do comando. Sem valores explícitos, o roteiro tenta usar o
commit do repositório de build e cria um identificador determinístico a partir
dele somente se a árvore estiver limpa. Em árvore modificada, commit e build
permanecem desconhecidos, salvo valores explícitos, para não atribuir o artefato
a um commit que não contém suas fontes. Git não é necessário na máquina que
executa o programa.

O roteiro audita arquivos proibidos e executa um smoke test Qt `offscreen`
isolado. Esse teste comprova somente o carregamento básico do runtime
empacotado, a criação de QApplication/widget, os metadados e a resolução segura
do caminho. Ele não comprova renderização visual da interface operacional,
login nem fluxos comerciais. Ele não inclui nem acessa o banco de `data/`.
Durante o desenvolvimento, o banco permanece em
`repositorio\data\sistema_acougue.db`. Uma instalação comercial validada usa
`%PROGRAMDATA%\Sistema-PDV\Producao\data\sistema_acougue.db` ou o equivalente
isolado de `Homologacao`. Nenhum banco é transferido automaticamente entre
esses locais; a migração administrativa explícita pertence a uma etapa futura.

### Homologação gráfica manual

Em uma VM Windows limpa, provisionar uma identidade temporária completa de
Homologação em HKLM e no `installation.json`, o estado de manutenção `IDLE`, o
grupo local e as ACLs descritas no contrato T60-B. Usar somente banco e
credenciais de teste sob a raiz isolada de Homologação em `%PROGRAMDATA%`.
Iniciar `Sistema-PDV.exe` sem o argumento de smoke e verificar abertura, escala,
fontes, foco, navegação e encerramento. Registrar ambiente e resultado; remover
somente os recursos temporários confirmados da VM. Nunca apontar esse
procedimento para o banco do estabelecimento.

O T59 não fornece instalador, atalhos, assinatura de código, atualização ou
rollback. O T60-B.1 definiu identidade, `%PROGRAMDATA%`, ACLs e instância única;
o T60-B.2 abaixo provisiona esses recursos somente para instalação inicial.
Atualização e recuperação de instalações incompletas continuam posteriores.

## Instalador Windows inicial

O T60-B.2 usa Inno Setup 7 para instalações novas de Produção e Homologação.
Primeiro gere e valide a distribuição T59; depois, com `ISCC.exe` do Inno Setup
7 instalado, execute:

```powershell
.\scripts\build_windows.ps1
.\scripts\build_installer_windows.ps1
```

Os instaladores e o relatório de hashes são publicados em `dist\installers`.
O roteiro compila os dois ambientes em diretório isolado e preserva a saída
anterior se houver falha. O pacote não contém banco, backups, logs, credenciais
ou dados operacionais.

A instalação exige elevação administrativa e usa caminhos fixos sob
`%ProgramFiles%\Sistema-PDV` e `%PROGRAMDATA%\Sistema-PDV`. Ela cria ou valida o
grupo local `Sistema-PDV-Operadores`, mas não autoriza contas automaticamente.
Um Administrador local deve executar, por exemplo:

```powershell
Add-LocalGroupMember -Group "Sistema-PDV-Operadores" -Member "DOMINIO\usuario"
```

A desinstalação preserva todos os dados em `%PROGRAMDATA%`. Por segurança, uma
nova instalação limpa é recusada enquanto esses dados ou evidências existirem;
recuperação, migração e atualização comercial não fazem parte desta etapa.
Instalação, desinstalação e execução são coordenadas pelo mesmo mutex global de
manutenção do ambiente. O aplicativo adquire esse mutex antes do mutex próprio
da instalação; nenhum fluxo depende apenas de procurar ou encerrar processos.
A estrutura Win32 usada pelo mutex acompanha a arquitetura atual do processo do
instalador e precisa ser revalidada se essa arquitetura mudar. Antes de um
release, instalação, desinstalação, ACLs e concorrência entre contas/sessões
devem ser homologadas em uma VM Windows limpa.

### Migração administrativa de dados T59

O T60-B.3 não procura nem transfere dados automaticamente. Em uma instalação
comercial nova, com o banco de destino ainda ausente, um Administrador Windows
elevado pode selecionar explicitamente o banco T59 da própria conta e executar:

```powershell
& "C:\Program Files\Sistema-PDV\Producao\Sistema-PDV.exe" `
  --t60-migrar-dados-legados `
  "$env:LOCALAPPDATA\Sistema-PDV\data\sistema_acougue.db" `
  --confirmar-ambiente "MIGRAR DADOS LEGADOS PARA PRODUCAO"
if ($LASTEXITCODE -ne 0) { throw "Migração administrativa recusada" }
```

Para Homologação, use o executável correspondente e a frase
`MIGRAR DADOS LEGADOS PARA HOMOLOGACAO`. Feche previamente todas as instâncias
do Sistema-PDV. O procedimento só aceita o `%LOCALAPPDATA%` resolvido pela API
do Windows para a conta atual; não use variável de ambiente para redirecionar a
origem. Links, junctions e outros redirecionamentos são recusados, e a origem é
revalidada sob exclusividade. O diretório comercial `data` deve estar totalmente
vazio, inclusive sem arquivos ocultos ou subdiretórios; nenhum conteúdo é
removido ou sobrescrito. O procedimento preserva origem, WAL/SHM e backups, e
não executa migrações T58.

O histórico fica em
`%PROGRAMDATA%\Sistema-PDV\<ambiente>\administrative\manifests\data-migrations`.
Se a identidade comercial estiver ausente ou divergente, a operação é recusada
antes de gravar nesse destino não confiável.
Falha após o início mantém `maintenance/state.json` restritivo e exige inspeção
administrativa; não repita apagando arquivos. Antes de uso comercial, homologue
todo o procedimento em VM Windows isolada com dados exclusivamente de teste.

### Manifesto de pacote comercial

O T60-B.4 acrescenta geração opcional de `package-manifest.json` ao build T59.
A configuração deve ficar fora da distribuição e declarar ambiente, pacote,
versões de origem, schema, política e referência de homologação. Exemplo mínimo:

```json
{
  "environment": "HOMOLOGACAO",
  "package_id": "sistema-pdv-homologacao-0.1.0-build1",
  "package_version": "0.1.0",
  "application_version": "0.1.0",
  "build_id": "win-build1",
  "commit_git": "0123456789abcdef0123456789abcdef01234567",
  "allowed_sources": [{"application_version": "0.1.0", "schema_version": 10}],
  "required_schema_version": 10,
  "update_policy_id": "T60-SEM-MIGRACAO-V1",
  "previous_application_compatibility_declared": true,
  "homologation_reference": "HOMOLOG-EXEMPLO-1",
  "schema_migrations": []
}
```

O `build_id`, versão e commit precisam coincidir com `build-report.json`. Para
gerar uma candidata não assinada:

```powershell
.\scripts\build_windows.ps1 `
  -BuildId win-build1 `
  -CommitGit 0123456789abcdef0123456789abcdef01234567 `
  -ConfiguracaoManifesto C:\release-seguro\manifesto-homologacao.json
```

Uma assinatura autorizada, quando existirem chave e política aprovadas, usa
`-ChavePrivadaManifesto C:\cofre\release-ed25519.pem` e
`-ChaveIdManifesto <id-aprovado>` no mesmo comando. A chave deve permanecer fora
do repositório, pacote e máquina operacional. Geração e auditoria sem assinatura
não tornam o pacote confiável. Nesta etapa nenhuma chave comercial está
autorizada e a âncora pública do runtime é vazia; somente testes usam chaves
efêmeras.

O verificador não instala, migra, restaura ou substitui arquivos. Mesmo uma
assinatura válida e uma matriz compatível retornam autorização de atualização
como falsa até o futuro coordenador T60 aplicar exclusividade, estado e decisões
de compatibilidade. Custódia/rotação/revogação de chaves, Authenticode e ensaio
offline em VM Windows limpa permanecem pendentes.

### Coordenador administrativo de atualização

O T60-C.1 fornece a fundação de preparação e o T60-C.2 acrescenta o backup
pré-atualização validado. O serviço não é chamado na abertura do PDV e ainda não
possui comando para atualização comercial. Quando o futuro fluxo administrativo
for autorizado, ele copiará o pacote externo para
`%PROGRAMDATA%\Sistema-PDV\<ambiente>\administrative\update-coordinator`,
verificará a cópia protegida e manterá o runtime bloqueado após
`BACKUP_VALIDATED`.

O diário encadeado e `maintenance/state.json` não são mecanismos de retomada
automática. Estado ausente, corrompido, divergente ou interrompido exige
manutenção administrativa. O backup usa a API SQLite, é validado novamente e
fica vinculado ao UUID por evidência com tamanho e SHA-256, sem retenção nem
restauração. T58, publicação, teste de saúde, conclusão e recuperação permanecem
apenas como interfaces futuras. Como a âncora comercial ainda é vazia, nenhum
fluxo real é aceito nesta etapa.

## Exportação de diagnóstico

Na página **Administração**, um Administrador pode escolher um diretório e usar
**Exportar diagnóstico**. A aplicação cria um ZIP local com manifesto técnico e
eventos selecionados reconstruídos dos logs; não envia arquivos pela internet.

O pacote não inclui SQLite, WAL, SHM, backups, logs brutos, caminhos locais,
operadores, IDs de venda ou credenciais. A coleta possui limites de tamanho e
quantidade, e logs ausentes ou corrompidos são declarados sem bloquear vendas.
Por segurança, a sessão administrativa é revalidada no momento da exportação.

## Catálogo essencial em memória

Após autenticar a operação, a aplicação prepara um snapshot imutável dos dados
essenciais de produtos. O SQLite continua sendo a fonte oficial; alterações de
produto recarregam todo o snapshot e falhas o tornam indisponível, sem reutilizar
silenciosamente dados antigos.

Cada instância fica vinculada a um único arquivo SQLite. Representações
equivalentes do mesmo caminho são aceitas, mas outro banco é recusado sem expor
seu caminho nem substituir o snapshot já carregado.

O T52 fornece apenas a base de leitura controlada. O fluxo normal continua no
SQLite e ainda não existe liberação automática de operação degradada, fechamento
ou cancelamento sem banco; essas decisões pertencem aos T53 e T54.

## Backup externo configurável

O backup externo é desabilitado por padrão. Para habilitar o destino de
diretório, defina a variável antes de iniciar a aplicação:

```powershell
$env:SISTEMA_PDV_BACKUP_EXTERNO_DIR = "E:\Sistema-PDV\backups"
python main.py
```

Quando configurado, o sistema cria primeiro um backup local consistente pelo
mecanismo do T55 e transporta a cópia em segundo plano. A primeira tentativa
ocorre ao abrir a operação e as seguintes a cada duas horas após o fim da
tentativa anterior. Falhas ficam registradas sem bloquear vendas.

O diretório precisa estar em mídia ou compartilhamento administrado e com
permissões adequadas. Informar outro caminho no mesmo disco não cria redundância
física. A implementação atual não envia para nuvem, não restaura dados e não
executa enquanto o programa estiver fechado.

## Testes

```powershell
python -m pytest -q
```

Na auditoria final do Marco 2, a suíte completa aprovou 1.078 testes automatizados.

### Testes Windows com AppContainer

Os testes `test_sid_diagnostico_e_deterministico_e_recusa_perfil_existente` e
`test_dacl_efetiva_com_appcontainer_real_suspenso` criam perfis AppContainer reais.
Na sandbox Windows do Codex, `CreateAppContainerProfile` retornou `0x80070002`
(`ERROR_FILE_NOT_FOUND`). A causa interna exata da restrição não foi identificada.
Em 04/12/2026, a execução pontual fora da sandbox, com autorização específica e
sem elevação administrativa, teve 2 aprovados, 0 falhas e 0 pulados.

No Codex, solicite autorização pontual para executar somente os dois testes
abaixo fora da sandbox. O mesmo comando pode ser executado no PowerShell normal
a partir da raiz do repositório.

```powershell
$appContainerTemp = Join-Path ([IO.Path]::GetTempPath()) ('pdv-appcontainer-' + [guid]::NewGuid().ToString('N'))
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider --basetemp $appContainerTemp -vv -rs `
  tests/test_integridade_host_windows.py::test_sid_diagnostico_e_deterministico_e_recusa_perfil_existente `
  tests/test_integridade_host_windows.py::test_dacl_efetiva_com_appcontainer_real_suspenso
```

Investigue falhas em outras máquinas. O mesmo HRESULT pode ter outra causa.
Preserve os critérios dos testes, sem desabilitá-los, enfraquecê-los ou adicionar
skips automáticos. Uma VM Windows dedicada poderá ser adotada futuramente.
O desenvolvimento atual pode continuar com a execução pontual.

## Estado de desenvolvimento

- Marco 2 concluído e homologado no escopo definido.
- 1.078 testes automatizados aprovados na auditoria final.
- 13 cenários de homologação manual aprovados pelo responsável.
- Migração SQLite v9 → v10 validada em banco temporário isolado.
- Revisão Visual 01–05 e Correções Finais 01/02 aprovadas.

## Limitações e próximos passos

O Marco 3 concentra as entregas de confiabilidade e preparação operacional, incluindo:

- recuperação e contingência após resultados de fechamento incertos;
- coordenação entre instâncias da aplicação;
- backup periódico e externo, restauração e segurança operacional;
- empacotamento e atualização para Windows;
- testes de desempenho e homologação com scanner e equipamento reais;
- ambiente durável e isolado para futuras homologações manuais.

Até a conclusão dessas etapas, o software deve ser tratado como projeto em desenvolvimento, não como solução pronta para produção.

## Documentação

- [Índice da documentação](docs/README.md)
- [Backlog oficial](docs/TICKETS_RENUMERADO.md)
- [Decisões](docs/DECISOES.md)
- [Arquitetura-alvo](docs/ARQUITETURA_ALVO.md)
- [Auditoria final do Marco 2](docs/AUDITORIA_FINAL_MARCO_2_SISTEMA_PDV.md)
- [Escopo da V1](docs/ESCOPO.md)

## Dados e segurança

O `.gitignore` exclui bancos SQLite, arquivos WAL/journal, backups, ambientes locais, temporários e credenciais. Antes de publicar ou compartilhar o repositório, revise também o histórico Git: ignorar um arquivo impede novas inclusões, mas não remove conteúdo já registrado em commits anteriores.
