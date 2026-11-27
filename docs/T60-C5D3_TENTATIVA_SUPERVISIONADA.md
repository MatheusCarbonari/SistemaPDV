# T60-C.5D.3 — Tentativa durável do diagnóstico supervisionado

## Fluxo administrativo

1. A entrada administrativa existente exige homologação. Sob uma única aquisição do mutex do C.4, comprova elevação, aplicativo encerrado, identidade comercial, ACLs, diário íntegro, estado `APPLICATION_PUBLISHED`, seletor `NEW` e `continuidade_autorizada`. A inspeção reautentica o pacote em staging, os inventários, o seletor e a publicação. O SQLite é aberto em modo somente leitura e imutável, sem auxiliares, para validar sua estrutura.
2. A reserva exclusiva em `operations/<UUID>/health/` vincula a tentativa à instalação, à assinatura e ao manifesto, ao seletor, ao inventário da versão selecionada, à evidência e ao evento da publicação, ao schema e à identidade física da imagem. O supervisor mantém em memória os 32 bytes do nonce e persiste apenas seu compromisso SHA-256. A criação do filho exige o recibo da reserva com o hash canônico e a confirmação de sincronização e releitura.
3. O supervisor reutiliza o mutex e envia o mesmo nonce no canal IPC privado do C.5C. O filho permanece sujeito à criação suspensa no AppContainer e no Job, à lista explícita de handles e às provas de token, acesso efetivo e imagem. A execução exige resposta autenticada vinculada às identidades dos dois processos, saída zero e encerramento confirmado do Job.
4. Sob o mesmo mutex, o serviço reconfirma a publicação, o SQLite, a imagem e as ACLs da tentativa. A partir do resultado observado, valida `ExecucaoSaude` contra o compromisso do nonce e a política `tecnica-offscreen`. O retorno técnico exige a publicação exclusiva de `health-run.json`, sincronização e releitura canônica. A inspeção posterior revela os documentos visíveis e sua coerência, mas não substitui o recibo de persistência.

As primitivas do C.5D.2 aceitam o verificador de ACLs do coordenador para conferir o diretório, o temporário antes da movimentação e o destino relido. O contrato JSON, a movimentação exclusiva e a sincronização permanecem os mesmos.

## Falhas e interrupções

| Situação | Resultado |
| --- | --- |
| Homologação ausente, estado inválido ou publicação inconsistente | Recusa antes da reserva. |
| Entrada `health` preexistente, mesmo vazia ou incompleta | Recusa de nova execução. |
| Reserva, sincronização ou releitura incerta | Recusa antes do filho, com preservação do que ficou no disco. |
| Timeout ou resposta recusada com encerramento confirmado | `health-failure.json` pode ser registrado se a publicação ainda for válida e o diretório contiver apenas a tentativa esperada, com ACLs comprovadas. |
| Interrupção, encerramento incerto, publicação divergente ou ACL não comprovada | Se houver Job criado, o caminho de limpeza fecha seu handle. Os artefatos anteriores ficam disponíveis para inspeção. |
| Resultado autenticado incompatível com a política ou com a tentativa | A execução é recusada. A falha pode ser registrada se a cadeia documental e as ACLs permitirem escrita segura. |
| Persistência do registro técnico incerta | A rota falha, inclusive se `health-run.json` estiver visível. O arquivo permanece para inspeção. |

A rota mantém o diário e o estado administrativo intactos, com a operação bloqueada em manutenção. `health-run.json` é um registro técnico. A autorização de continuidade administrativa permanece fora desta etapa.

## Validação

Os testes usam instalações fictícias, pacote assinado com chave efêmera e criação do processo simulada. Exercitam o supervisor com o enquadramento e o validador reais do protocolo. Conferem a ordem da reserva e do IPC, o mutex, a rejeição de nova tentativa, as falhas de persistência e a preservação dos demais arquivos da instalação.

As regressões selecionadas do coordenador, publicação, diagnóstico, evidência de saúde, manifesto, layout e host somaram 357 testes aprovados e 15 pulados no Windows com Python 3.14.4. Os testes pulados exigem build PyInstaller opt-in, acesso elevado ao volume ou privilégio de criar symlink.

`DIAGNOSTICO_HOMOLOGADO = False` em produção. A execução do binário congelado em VM Windows elevada, a sincronização real do volume NTFS e a cobertura `qwindows` continuam pendentes de homologação.
