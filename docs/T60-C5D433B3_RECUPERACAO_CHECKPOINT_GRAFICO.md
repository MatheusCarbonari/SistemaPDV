# T60-C.5D.4.3.3-B3 — Evidências de recuperação

O núcleo inspeciona bytes autenticados pelo B1 e verifica evidências para
confirmar exatamente o candidato vigente de um `pending`. Usa uma sessão
com desafio de 32 bytes e relógio monotônico. O chamador fornece a prova
UTC já verificada na finalidade de recuperação e as chaves públicas
provisionadas. A função retorna evidência documental em memória.

Autorização e reserva são documentos JSON canônicos T60 com LF, esquema
fechado, limite individual de 8 KiB e assinatura Ed25519 destacada em
domínios distintos. Vinculam instalação, produto, ambiente, raiz, chave,
finalidade, desafio, UUID da pendência, SHA-256 dos bytes observados e
fronteira do candidato. A fronteira inclui sequência, digest do registro,
digest do histórico de emissores e revogações e piso UTC. A reserva inclui
a fronteira confirmada anterior, inclusive nulo explícito quando aplicável,
revisão externa, piso e digest da autorização. A reserva deve declarar
cobertura completa. A faixa inteira da prova UTC deve estar dentro das
janelas das evidências e da vigência do candidato.

## Recuperação administrativa local aprovada nesta fase

O caminho local é separado do verificador documental de evidências externas.
Ele usa a elevação Windows e a verificação do host administrativo empacotado
do T60. A inspeção captura o digest do documento B1 e a identidade física do
checkpoint sob o mutex de manutenção. Esses dados são precondições de
concorrência, não credenciais. Na confirmação explícita, o serviço confere
novamente a identidade da instalação, as DACLs, o arquivo e os bytes observados.

O pendente é a primeira fase. A recuperação sincroniza o volume e relê esse
pendente antes de publicar um confirmado que preserva os bytes assinados, a
sequência, os emissores e as revogações. O piso UTC só pode avançar. A segunda
fase reutiliza a publicação NTFS e a releitura autenticada do B2. Uma falha
deixa o estado encontrado para inspeção. A existência de um confirmado após
resultado incerto não gera recibo. Só a chamada que comprovou a publicação
com prova UTC ainda vigente pode emitir um novo recibo.

O serviço exige uma prova UTC atual e vinculada a um novo desafio e à
finalidade local de recuperação. O HMAC autentica o documento e seu histórico.
A inspeção do arquivo corrente e a prova temporal são condições adicionais.
Uma restauração integral de um estado antigo válido e ainda vigente,
realizada fora do controle do PDV, pode passar nessas verificações. A
detecção dessa restauração está fora da garantia desta versão. Uma cópia
antiga substituída antes da inspeção também pode ser indistinguível quando
não existe evidência confiável de um estado posterior. A troca após a
inspeção é recusada pela conferência de bytes e identidade física.

Nesta fase, a recuperação local dispensa autoridade e registro remotos.
O verificador externo permanece isolado e o protocolo abaixo serve de
referência para uma arquitetura futura. A origem operacional da prova
UTC e o provisionamento confiável ainda precisam estar disponíveis ao
host. Sem essas entradas, a operação fica bloqueada. A integração com a
entrada do host e as operações comerciais fica fora deste recorte.

### Pendências antes da integração

- Disponibilizar um provedor UTC operacional e definir seu modelo de confiança
  offline, com fonte provisionada e evidência temporal verificável.
- Exigir confirmação explícita da operação na futura entrada do host, vinculada
  ao checkpoint e ao candidato inspecionados.
- Antes do merge, executar o fluxo local com barreiras reais de volume NTFS
  e reabrir o checkpoint em processo independente. Os testes simulados atuais
  não comprovam esse cenário de recuperação.
- A detecção de restauração integral de um estado antigo permanece fora da
  garantia desta versão.

## Protocolo externo de referência

1. **Reservar.** A autoridade verifica a identidade e a autorização
   específica, inclusive revogação. Em uma transação compare-and-set no
   registro monotônico por instalação, confere revisão, predecessor e todo
   avanço já admitido, consome a autorização e grava a intenção antes da
   publicação. Só então assina uma resposta de reserva vigente vinculada
   ao desafio. Outra sessão ou autorização concorrente não pode reservar
   a mesma fronteira enquanto a intenção estiver em aberto.
   Prazo vencido não apaga intenção incerta. Antes da integração, definir
   como a autoridade cerca reservas ativas e trata revogação posterior à
   emissão da resposta, inclusive no intervalo até a escrita local.
2. **Confirmar.** Uma futura integração revalida sessão, identidade, DACL
   e os bytes do pendente sob o mutex T60. Reutiliza as barreiras e releituras
   do B2. A confirmação externa é idempotente para o mesmo ID da reserva
   e para a evidência exata da gravação e avança a fronteira. Se algum
   lado ficar incerto, o fluxo exige reconciliação. Uma leitura documental
   jamais origina recibo de uma chamada anterior.
3. **Reconciliar.** Exigir nova autorização e novo desafio, vinculados à
   reserva anterior, ao estado local autenticado e ao estado externo corrente.
   Se a publicação já ocorreu, reconciliar documentalmente sem emitir
   recibo histórico. Se ainda houver o pendente exato, admitir nova tentativa
   somente mediante decisão externa explícita. Divergência, restauração
   antiga, perda do histórico ou checkpoint ilegível bloqueiam.

O B2 atual grava apenas localmente. Para admitir recuperação, o registro
externo precisa de um baseline independente comprovado e de cobertura
dos avanços seguintes, incluindo candidatos admitidos antes da substituição.
Uma cópia local selada ou a sequência declarada pela máquina não estabelece
esse baseline. Se houver lacunas, a declaração de cobertura completa deve
ser recusada. Uma integração futura poderia transportar o desafio e a resposta
por uma estação administrativa autorizada. O caixa local fica fora desse fluxo.

O verificador aceita a declaração assinada apenas para a sessão em memória.
O consumo único, a verificação de revogação e a reserva durável pertencem à
autoridade externa. O módulo não fornece servidor, cliente operacional,
provisionamento confiável ou entrada de publicação externa. Essas dependências
precisam estar efetivamente disponíveis e verificáveis antes de habilitar
escrita pelo protocolo externo.
