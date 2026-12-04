# T60-C.5D.4.3.3-B2 — Importação ordinária do checkpoint gráfico

O serviço recebe os bytes do registro e do envelope Ed25519. O chamador
administrativo fornece o contexto da instalação, uma fonte previamente
autenticada para o provisionamento B1 e o provedor de prova UTC. O serviço
confere a identidade comercial e o descritor da instalação, o vínculo do
provisionamento e as DACLs da área administrativa. A origem do segredo e das
chaves raiz permanece fora do pacote candidato. O provisionamento real e o
comando do host ficam para a integração administrativa.

A exclusividade usa o mesmo mutex global por produto e ambiente da manutenção
T60. A instalação precisa ter previamente o diretório
`administrative/graphic-trust` e um `checkpoint.json` autenticado. O importador
recusa ausência, incompatibilidade, mutex abandonado e pendência preexistente.
O primeiro registro tem de corresponder ao piso da raiz. Os seguintes avançam
uma unidade. Uma repetição autenticada e vigente do registro confirmado é
idempotente e retorna sem identificador de operação ou gravação.

A prova UTC tem um desafio aleatório de 32 bytes por operação e finalidade
`graphic-trust-import:v1`. O provedor responde com evidência já verificada e
uma faixa conservadora de UTC que deve cobrir o uso até o prazo monotônico.
A consulta ocorre antes de adquirir o mutex para que a latência do provedor
não retenha a manutenção. O provedor operacional precisa limitar sua própria
espera. Sob exclusividade, o serviço revalida a identidade e o frescor da
prova e usa o maior UTC do checkpoint autenticado corrente. A faixa inteira
deve satisfazer os limites de emissão, retrocesso e expiração do contrato.
Sem prova válida, a operação é recusada. O maior UTC confirmado é preservado.

Para cada fase, a gravação exclusiva sincroniza um temporário no mesmo
diretório. O serviço relê e autentica esse arquivo, confere o predecessor,
substitui por MoveFileExW no mesmo volume, sincroniza o volume NTFS e relê
o destino verificando identidade física, bytes, DACL e HMAC. Uma barreira
inicial também comprova a base para uma nova gravação. A fase pendente
carrega o predecessor e o candidato. A segunda fase só começa depois
da barreira e releitura do pendente. O prazo da prova é conferido antes de
cada substituição e novamente após a barreira e a releitura autenticada
finais, ainda sob o mutex. O recibo exige prova válida nesse encerramento,
pois comprova que a chamada completou a publicação autorizada.

Uma falha anterior à primeira substituição preserva o predecessor. Depois
de uma substituição, o destino visível pode refletir a nova imagem mesmo que
a chamada falhe. Se a prova expirar durante a última barreira ou releitura,
a chamada falha sem recibo e o confirmado permanece publicado. Temporários
órfãos ficam fora da leitura. Um pendente visível bloqueia novas importações.
Um confirmado visível autentica-se como documento histórico. Uma repetição
não reconstrói recibo, e um avanço distinto sincroniza e confere a base antes
de gravar. A recuperação explícita de pendências fica para B3.

O nome de staging v1 usa um HMAC em domínio próprio sobre instalação, raiz,
identificador do segredo, operação, fase, volume, identificador físico e
digest dos bytes. A identidade é capturada no descritor da criação exclusiva
e conferida antes e depois de renomear o temporário para o nome selado, sem
sobrescrever entradas. O formato persistente do checkpoint é o mesmo.

A limpeza é oportunista, sob o mutex e apenas antes de um avanço ordinário
com predecessor confirmado. Examina somente o diretório de confiança
protegido e exige tipo regular, vínculo único, ACL comprovada, nome, selo
válido e o mesmo histórico já coberto pelo confirmado corrente. Exclui pelo
handle usado para verificar a identidade e os bytes, sem compartilhar escrita
ou exclusão. O checkpoint, evidência divergente e temporários antigos, sem
selo ou interrompidos antes da selagem são preservados. Uma falha isolada de
limpeza deixa o arquivo e não impede a publicação. O acúmulo de arquivos
que não podem ser autenticados continua sendo um risco operacional. Uma
limpeza administrativa deles exige um contrato próprio.

O HMAC local pressupõe que o provisionamento e a autoridade administrativa
permaneçam confiáveis. Uma restauração integral de um estado anterior válido
ultrapassa essa garantia. Os testes do B2 simulam falhas e disputa do mutex.
Os testes em processos Windows separados usam gravação exclusiva com fsync,
MoveFileExW e reabertura autenticada. O grupo
`test_checkpoint_barreira_real_ntfs_e_processo_separado` exige elevação
pontual para sincronizar o volume NTFS. A saída abrupta do processo com
reabertura independente verifica os estados esperados nas fronteiras
ensaiadas. Perda de energia e falha física de armazenamento não são
simuladas por esses ensaios.
