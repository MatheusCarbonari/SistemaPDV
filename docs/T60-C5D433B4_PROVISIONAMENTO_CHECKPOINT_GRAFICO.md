# T60-C.5D.4.3.3-B4.1 — Provisionamento gráfico

O serviço interno exige o host instalado, empacotado e elevado. Resolve a
identidade por HKLM64 e pelo descritor da instalação. Verifica as DACLs e o
inventário autenticado pelo pin existente do Setup. No diretório do host,
o inventário cobre o executável e `_internal`. Os únicos itens laterais
admitidos são o próprio manifesto e o diretório regular `integrity` de payloads.

## Âncoras do Setup em HKLM64

O Setup e o desinstalador adquirem primeiro o mutex do ambiente e depois o
do catálogo do produto. Uma disputa bloqueia a operação. O Setup conserva
ambos até o início de `ssPostInstall` ou até a saída antecipada. A finalização
mantém sua própria aquisição do mutex do ambiente.

Depois de persistir `INSTALLING`, o helper abre cada nível de
`SOFTWARE\Sistema-PDV\Installations\{UUID}` em 64 bits. Cada chave nova nasce
com descritor protegido em `RegCreateKeyExW`, proprietário Administradores e
controle total de SYSTEM e Administradores. O catálogo e o UUID também concedem
`ReadKey` explícito ao SID local dos operadores, sem propagação ao segredo.
Âncoras compartilhadas compatíveis são reutilizadas sem alterações de ACL.
A verificação de escrita inclui ACEs somente de herança. Uma colisão no UUID,
um catálogo parcial ou uma ACL incompatível exigem investigação administrativa.

Somente uma chave individual recém-criada recebe os sete valores da identidade
e do pin. O helper sincroniza, reabre e confere os valores antes de devolver o
UUID. A criação é atômica por chave. Uma interrupção pode deixar dados parciais
e não autoriza reparo automático. O Inno registra apenas a remoção do UUID com
`dontcreatekey uninsdeletekey`. Chaves compartilhadas e ProgramData permanecem.

Em VM descartável com snapshot limpo, o comando elevado
`python -B -m tests.test_ancoras_registro_windows --vm-hklm-descartavel`
exercita as duas ordens em uma árvore de teste exclusiva em HKLM64. O ensaio
usa o grupo interno Usuários como leitor de teste. A homologação do Setup
ainda exige o grupo real do PDV, sessão de operador sem elevação, concorrência
entre processos e desinstalação isolada dos dois ambientes.

## Provisionamento gráfico

A política raiz canônica por ambiente deve ser aprovada independentemente dos
candidatos gráficos, incorporada ao runtime e abrangida pelo pin aprovado do
host. Ela contém as três chaves públicas, a geração, o piso e os perfis.
O provisionamento deriva a configuração B1 vinculando o UUID da instalação
e um identificador HMAC local. A subchave HKLM64 `GraphicTrust` da instalação
guarda `RootConfiguration`, `HmacKeyId` e `HmacSecret`. A DACL protegida
admite apenas Administradores e SYSTEM. Os 32 bytes do segredo são gerados
localmente e gravados diretamente no Registro.

A instalação nova requer o estado protegido `INSTALLING` da mesma identidade,
uma área gráfica ausente e o marcador `GraphicTrustProvisioningState` com
`authorized-v1`. A função interna consome essa autorização sob o mutex e
sincroniza `started-v1` antes de gravar material ou criar arquivos. Depois de
sincronizar e reler o material, publica o `checkpoint.json` inicial com
substituição exclusiva, barreira NTFS e releitura autenticada. Marca
`ready-v1` somente depois dessas verificações. A leitura exige essa marca,
a política aprovada e um checkpoint autenticável. Atualizações e repetições
do provisionamento pronto apenas verificam os dados existentes.

Uma interrupção após consumir a autorização deixa `started-v1` bloqueado
para inspeção técnica ou reparo explícito. Perda posterior do checkpoint, do
segredo ou do marcador também bloqueia. O serviço não recria material,
limpa evidências ou redefine a autorização. A proteção local não detecta
restauração integral de estado antigo. Os ensaios desta etapa não comprovam
durabilidade em perda de energia.

A distribuição atual ainda carece da política raiz aprovada para produção
e homologação. A tabela de políticas fica vazia. Após verificar o pin e a
árvore instalada, o Setup novo sonda o host por uma entrada privada. Sem
política aprovada, o Setup conclui a instalação comum em `IDLE`, sem
autorização gráfica, segredo ou checkpoint.

Com a política aprovada, o Setup grava em HKLM64 o SHA-256 de uma prova
aleatória de 32 bytes e sincroniza o Registro antes de emitir
`authorized-v1`. Só o processo lançado pelo Setup recebe a prova original
pelo stdin redirecionado. O argumento apenas seleciona a entrada privada.
A comparação com o digest protegido e o consumo da autorização acontecem
sob o mutex administrativo. A tentativa seguinte com a mesma prova é recusada.

O Setup libera o mutex para que o host possa adquiri-lo e o readquire antes
de confirmar `ready-v1` e publicar `IDLE`. Nesse intervalo, a instalação
permanece em `INSTALLING`, e a leitura operacional exige `IDLE`. Falhas
ou resultados incertos preservam o bloqueio para manutenção. Atualizações,
instalações anteriores e repetições do Setup seguem sem emissão automática
de autorização. Este fluxo não tenta reparar uma instalação interrompida.

A habilitação exige as políticas canônicas aprovadas por ambiente, incorporadas
ao runtime com novo inventário e pin aprovados. A homologação do instalador em
Windows/NTFS deverá comprovar a cadeia completa.

## B4.2 — Inspeção e recuperação administrativas

As entradas do host são `--t60-inspecionar-checkpoint-grafico` e
`--t60-recuperar-checkpoint-grafico`, sem argumentos adicionais. Ambas
exigem console Windows com entrada e saída de console, elevação, identidade
válida, host instalado e material B4.1 em `ready-v1` com instalação em
`IDLE`. O diagnóstico e a entrada privada do Setup têm despachos separados.

O comando de recuperação inspeciona a pendência novamente e mostra somente
estado, identidade, UUID, sequência, piso UTC e digests públicos. A
confirmação exige o UUID exato na mesma sessão. O B3 recebe a observação
original e volta a conferir bytes, identidade física e demais pré-condições
sob o mutex. Um resultado incerto exige nova inspeção. Um checkpoint já
confirmado pode ser consultado e não origina recibo histórico.

A verificação do pin pelo próprio host ocorre após seu lançamento. Para o
B4.2, o processo pai deve ser o executável dedicado
`installer/Sistema-PDV-Graphic-Trust.exe`, com caminho protegido, inventário
autenticado por digest aprovado para o ambiente, token elevado da mesma identidade e processo ainda
ativo. O lançador, quando publicado, deverá verificar independentemente o
pin HKLM64 e o inventário do host antes de iniciar o processo e manter seu
console interativo. A lista de digests aprovados está vazia. Iniciar
diretamente o host, inclusive de um console elevado, não supre essa cadeia.
A retomada operacional depende tanto das políticas raiz quanto da aprovação
do lançador e da homologação em Windows/NTFS com o novo inventário do host.

## B4.3 — Lançador e ordem de aprovação

O lançador dedicado é um executável de console Python/PyInstaller em modo
`onedir`. Ele reaproveita a resolução de identidade, o pin HKLM64 e a
verificação integral do host, que executa em processo separado antes de
carregar o host. O Setup instala o executável, seu runtime separado
`_graphic-trust-runtime` e seu inventário no diretório protegido `installer`.

O lançador fixa o executável, o inventário e cada arquivo de `_internal`
com handles Win32 que recusam escrita e exclusão. Os handles dos diretórios
recusam exclusão. A DACL limita a criação de novos nomes, e a árvore física
é revalidada antes da criação do processo e novamente enquanto o filho
está suspenso. Os handles permanecem abertos até o filho sair. O Job Object
vincula o filho na criação e encerra sua árvore de processos se o lançador
terminar inesperadamente. O filho usa o mesmo console e recebe apenas o
comando gráfico escolhido. O ambiente do filho exclui variáveis herdadas
do interpretador e do empacotador.

A ordem de build e aprovação é independente do conteúdo do host:

1. Compile o lançador e gere seu manifesto canônico
   `graphic-trust-launcher-integrity.json`. Preserve os bytes de toda a
   pasta `Sistema-PDV-Graphic-Trust`. A análise do lançador deve excluir o
   módulo `comandos_checkpoint_grafico_service.py` que contém as aprovações
   do host.
2. Após revisão, aprove o SHA-256 desse inventário por ambiente. Somente em
   uma revisão posterior de habilitação, incorpore esse pin em
   `_LANCADORES_APROVADOS`. Reutilize o artefato aprovado em
   `build_windows.ps1` com `-DistribuicaoLancadorGrafico` e
   `-LancadorGraficoSha256Aprovado`. O script autentica a origem e a cópia.
3. Gere e aprove o pin do novo inventário do host. O instalador exige ambos
   os pins, verifica as fontes e confere o lançador copiado na finalização.
   O pin do host continua sendo publicado no HKLM64 pelo Setup. A aprovação
   do instalador e do lançador continua sujeita à política de distribuição.

A lista de lançadores aprovados e o catálogo de políticas raiz permanecem
vazios. A fixação cobre os objetos existentes e a DACL protege os diretórios
contra alterações por identidades sem autorização. O modelo continua
dependente da integridade da administração local do Windows e não detecta
restauração integral de estado antigo. O uso operacional depende de aprovação
das políticas, dos artefatos e dos ensaios com Setup, host instalado e console
Windows real.
