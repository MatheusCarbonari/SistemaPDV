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

## Protocolo externo a implementar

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
ser recusada. A integração futura pode transportar o desafio e a resposta
por uma estação administrativa autorizada. O caixa local fica fora desse fluxo.

O verificador aceita a declaração assinada apenas para a sessão em memória.
O consumo único, a verificação de revogação e a reserva durável pertencem à
autoridade externa. O módulo não fornece servidor, cliente operacional,
provisionamento confiável ou entrada de publicação. Essas dependências
precisam estar efetivamente disponíveis e verificáveis antes de habilitar
escrita privilegiada.
