# T60-C.5C — Diagnóstico técnico do executável publicado

O diagnóstico é uma leitura administrativa sob o mesmo mutex de publicação do T60-C.4. O resultado tipado é transitório. A execução fica indisponível neste build até homologação da cadeia de integridade do host e do isolamento. O contrato de entrada exige `APPLICATION_PUBLISHED`, seletor `NEW` e inspeção atual que confirme `continuidade_autorizada`.

## Cadeia e isolamento

1. O host elevado resolve sua identidade pelo registro e pelo descritor protegido. O serviço comprova aplicativo encerrado, mutex não abandonado e DACLs administrativas. A inspeção C.4 usa essa exclusividade para reautenticar o pacote, conferir diário, manutenção, migração, inventários, seletor e evidência final. Antes de devolver o resultado, revalida a cadeia e o seletor.
2. O supervisor mantém um handle do SQLite com `FILE_SHARE_READ`, que exclui escrita e exclusão concorrentes. Exige ausência de WAL, SHM e journal antes e depois, sob mutex. O validador T60 reaproveitado usa `mode=ro&immutable=1` e comprova integridade, chaves estrangeiras e estrutura T58. A impressão digital canônica cobre a projeção aprovada de colunas, índices e chaves estrangeiras. O diagnóstico também rejeita objetos extras e colunas ocultas. O filho recebe versão e hash da estrutura, sem caminho, URI, handle ou registros do banco.
3. A imagem vem da seleção protegida e do inventário assinado. O supervisor fixa a leitura, confere identidade física e bytes, cria suspenso e comprova caminho, identidade, hash, token e associação ao Job antes de retomar. Os inventários integrais, incluindo DLLs e plugins, são conferidos sob mutex. As DACLs da instalação bloqueiam alterações pelos operadores.
4. O filho inicia em AppContainer não elevado de integridade baixa, sem capacidades, com lista explícita de três handles em `STARTUPINFOEX`. O Job é associado na criação, permite um único processo e usa `KILL_ON_JOB_CLOSE`. Prazo monotônico, códigos de saída e observação da árvore fazem parte do aceite.
5. O pipe local de pedido tem uma instância, proprietário administrativo e DACL protegida para Administradores e SYSTEM. O Windows informa o PID do servidor, confrontado com o handle de consulta do host. O filho confere caminho do host e identidades de processo, incluindo instantes de criação. O handle de pedido é de leitura e o de resposta é de escrita em um pipe anônimo protegido. O protocolo canônico v1 vincula nonce, UUID, instalação, ambiente, pacote, versão, build, hashes da imagem, seletor, evidência C.4 e contrato estrutural. A resposta tem campos fixos e é validada uma única vez, após a saída observada pelo supervisor. Quadros adicionais fazem o transporte recusar a resposta.
6. A entrada do payload precede a inicialização normal e é terminal. Ela testa o bootloader PyInstaller, extensões nativas, a biblioteca SQLite com SQL fixo em memória e um widget oculto Qt `offscreen`. A comparação com o schema usa o contrato puro do pacote congelado e o supervisor comprova separadamente o banco somente leitura.

O host administrativo passou a `onedir` console para que as DLLs permaneçam na árvore protegida `maintenance\_internal` e o resultado possa sair no console. O payload e o launcher mantêm seus modos de build. A publicação coordenada aceita o novo formato de pacote e continua instalando somente o payload versionado. Uma instalação anterior precisa receber o novo host por provisionamento homologado. A distribuição `onefile` elevada extrai dependências para uma área temporária antes de entrar no código Python. [PyInstaller, modo de operação](https://pyinstaller.org/en/stable/operating-mode.html#how-the-one-file-program-works)

## Cobertura e pré-requisitos de homologação

- Testes automatizados usam instalações fictícias, banco em `tmp_path` e âncoras efêmeras de teste. Exercitam o estado publicado, manutenção restrita com seletor `NEW`, escrita concorrente, sidecars, adulteração de staging e DLL, protocolo, falhas de I/O e esvaziamento do Job. Não há âncora comercial preenchida.
- A prova congelada opt-in usa o spec T59 real. A execução local sem elevação permite confirmar recusa a chamadas e canais forjados, smoke T59 em diretório vazio, limite de processo e encerramento de um filho suspenso quando seu supervisor termina. O teste positivo opt-in usa um condutor elevado de laboratório com o mesmo protocolo e o payload real, sem registro ou pacote comercial. Esse teste exige Windows elevado.
- A homologação ainda exige uma VM Windows com host elevado autêntico, conta de operador distinta e ACLs finais. O procedimento separado abaixo provisiona `RX` para o SID de `SistemaPDV.Diagnostico.<UUID da instalação>` somente no payload selecionado de homologação. Conferir travessia, negação de acesso a dados e objetos comerciais, e proveniência do Setup na VM.
- A cobertura de Qt desta etapa é `offscreen`. `qwindows` exige ensaio separado em um desktop Windows isolado. O teste positivo do condutor elevado e a homologação do fluxo administrativo completo são verificações distintas.

```powershell
$env:SISTEMA_PDV_TESTAR_DIAGNOSTICO_CONGELADO = '1'
python -m pytest tests/test_diagnostico_pyinstaller_windows.py -q -rs
```

## Arquivos do ticket

| Área | Arquivos |
| --- | --- |
| Entradas | `main.py`, `maintenance_host.py` |
| Diagnóstico e IPC | `services/diagnostico_publicado_service.py`, `services/diagnostico_win32.py`, `services/entrada_diagnostico_service.py`, `services/protocolo_diagnostico_service.py` |
| Contratos existentes | `services/contexto_instalacao_service.py`, `services/coordenador_atualizacao_service.py`, `services/publicacao_aplicacao_service.py`, `database/contrato_estrutura.py`, `database/migracoes.py`, `database/schema.py` |
| Empacotamento e instalador | `packaging/windows/Sistema-PDV.spec`, `installer/windows/Sistema-PDV.iss`, `installer/windows/provision_installation.ps1`, `tools/instalador_windows.py` |
| Testes | `tests/test_diagnostico_publicado_service.py`, `tests/test_diagnostico_pyinstaller_windows.py`, `tests/test_contexto_instalacao_service.py`, `tests/test_instalador_windows.py` |
| Documentação | `docs/T60-C5C_DIAGNOSTICO_PUBLICADO.md` |

## Resultado no Windows de desenvolvimento

| Execução | Resultado |
| --- | --- |
| Testes focados e contexto de instalação | 49 passaram |
| Regressões T55/T58/T59/T60 | 405 passaram, 8 foram ignorados |
| Suíte completa padrão | 1.647 passaram, 16 foram ignorados. Os ensaios de build foram executados separadamente com seleção explícita. |
| Binários do spec PyInstaller real | 6 passaram, 1 foi ignorado pela ausência de elevação. Inclui recusa de canal forjado em AppContainer, inspeção da lista de herança por identidade de objeto, limite de processos e encerramento do filho suspenso após a morte do supervisor. |
| Verificações estáticas | Sintaxe PowerShell, `pip check` e `git diff --check` passaram. |
| Prova C.5B preservada, executada separadamente | 19 passaram e a sonda `heranca_minima` falhou. A mesma falha foi reproduzida numa cópia temporária do HEAD T60-C.4, sem a rota C.5C. O ensaio de herança por identidade de objeto do C.5C passou. |

## Correção da integridade e do provisionamento Windows

`maintenance-host-integrity.json` é um contrato separado. Ele lista, por caminho relativo, tamanho e SHA-256, o executável administrativo e todos os arquivos em `_internal`. `maintenance\integrity` continua reservado aos inventários de payload versionado. O build T59 produz o inventário e informa seu hash. O build do Setup exige um pin externo aprovado (`-HostIntegritySha256Aprovado`) e rejeita a troca simultânea do host e do inventário. O pin deve ser obtido do build aprovado por um canal confiável.

O Setup deve ser autenticado antes da execução, por assinatura do emissor ou distribuição do hash do Setup por canal independente e autenticado. O pin aprovado é incorporado ao Setup e gravado junto à identidade no HKLM64. A finalização compara o valor compilado com o HKLM64 e valida a árvore com o PowerShell, antes de concluir o provisionamento inicial existente. Nas verificações posteriores, o verificador externo usa o valor do HKLM64, a identidade da instalação e as DACLs do registro, do host e do inventário. Use uma cópia do helper proveniente do Setup verificado ou da revisão aprovada. Um inventário e seus binários no mesmo diretório fornecem material para conferência, e o pin independente fornece a autenticação. A fronteira de confiança inclui administradores do Windows e a cadeia de distribuição do Setup.

Instalações anteriores ao pin exigem provisionamento autenticado em etapa própria. `check-host` recusa a ausência da âncora.

O helper `installer/windows/provision_installation.ps1` disponibiliza dois modos administrativos sob o mutex T60. As chamadas usam PowerShell do sistema com `-NoProfile`, processo elevado e os argumentos do contrato do instalador. Em `check-host`, o SHA-256 do host recebido da linha de comando é dispensado. Em `provision-diagnostic`, `VersionId`, `ApplicationVersion`, `BuildId`, `PackageId` e `IntegritySha256` devem corresponder ao seletor protegido da versão publicada.

| Modo | Efeito |
| --- | --- |
| `check-host` | Confere identidade HKLM64, pin, inventário, árvore física e ACLs a partir de um processo externo ao host `onedir`. |
| `provision-diagnostic` | Exige ambiente de homologação e `APPLICATION_PUBLISHED`. Valida a seleção e seu inventário, recusa perfil preexistente, deriva o SID no Windows, inspeciona ACEs explícitas e herdadas e concede `RX` somente na raiz do payload selecionado. Reconfere a herança no payload e preserva as demais versões. |

O procedimento de provisionamento não inicia o host. Se a prova posterior à concessão recusar uma ACL, o diagnóstico permanece indisponível. Uma ACE de RX já gravada fica limitada à versão selecionada. Antes de retomar um filho, o supervisor tem uma segunda checagem com `AccessCheck` sobre o token AppContainer criado suspenso. Ela exige RX no payload e recusa qualquer direito de escrita sobre o payload e a árvore operacional e administrativa. A sessão de desenvolvimento comprovou essa checagem com um AppContainer real e arquivos inertes. O ensaio integral com Setup, HKLM64 e ACLs finais permanece pendente em VM elevada. A aprovação também precisa validar a entrada externa protegida que encadeia a conferência à execução. Este build não oferece um caminho de lançamento operacional do diagnóstico nem um override por variável, argumento ou registro. [Modelo de acesso AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer) [AccessCheck e DACLs](https://learn.microsoft.com/en-us/windows/win32/secauthz/how-dacls-control-access-to-an-object)

Arquivos da correção

- Build e instalação em `scripts/build_windows.ps1`, `scripts/build_installer_windows.ps1`, `tools/instalador_windows.py`, `installer/windows/Sistema-PDV.iss` e `installer/windows/provision_installation.ps1`.
- Inventário e isolamento em `services/integridade_host_service.py`, `services/publicacao_aplicacao_service.py`, `services/diagnostico_win32.py`, `services/diagnostico_publicado_service.py`, `services/protocolo_diagnostico_service.py` e `maintenance_host.py`.
- Regressões em `tests/test_integridade_host_windows.py`, `tests/test_instalador_windows.py`, `tests/test_provisionamento_payload_windows.py`, `tests/test_diagnostico_publicado_service.py` e `tests/test_publicacao_aplicacao_service.py`.

O inventário de uma cópia temporária do host PyInstaller real, com 641 arquivos, foi conferido pelos validadores Python e PowerShell. O teste dessa cópia não executou o host. As sondas com token real usaram um AppContainer de desenvolvimento criado suspenso e arquivos inertes, sem usar o HKLM da instalação do PDV.

| Validação da correção | Resultado |
| --- | --- |
| Contrato do host e DACLs Windows | 30 passaram |
| Regressões de instalação, layout, diagnóstico e publicação | 334 passaram, 8 foram ignorados |
| Binários PyInstaller reais | 6 passaram, 1 foi ignorado por falta de elevação |
| Suíte completa no Qt padrão | 1.684 passaram, 17 foram ignorados |
| Sintaxe dos três scripts PowerShell, `pip check` e `git diff --check` | Passaram |

A primeira execução padrão teve um timeout de foco Qt e o caso passou quando reexecutado isoladamente. O ensaio com a suíte inteira em `offscreen` teve oito falhas de foco e layout. A repetição completa no modo padrão é a registrada na tabela.
