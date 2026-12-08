# T60-C.5D.4.3.3-B4.1 — Provisionamento gráfico

O serviço interno exige o host instalado, empacotado e elevado. Resolve a
identidade por HKLM64 e pelo descritor da instalação. Verifica as DACLs e o
inventário autenticado pelo pin existente do Setup. No diretório do host,
o inventário cobre o executável e `_internal`. Os únicos itens laterais
admitidos são o próprio manifesto e o diretório regular `integrity` de payloads.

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
e homologação. A tabela de políticas fica vazia. Para habilitar a operação,
o responsável pela confiança gráfica precisa aprovar os bytes canônicos
de cada ambiente, incluí-los no runtime e aprovar o novo pin do host.
Também é necessário ligar o fluxo autenticado do Setup novo à emissão única
da autorização e à chamada do serviço, enquanto o status protegido ainda é
`INSTALLING`. O Setup atual não emite essa autorização. Nenhum comando de
inspeção ou recuperação foi habilitado nesta etapa.
