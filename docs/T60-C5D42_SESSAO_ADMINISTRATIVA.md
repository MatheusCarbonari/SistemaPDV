# T60-C.5D.4.2 — Sessão administrativa e histórico da publicação

## Sessão do diagnóstico

`diagnosticar_aplicacao_publicada` continua sendo a entrada do C.5D.3. Ela adquire a exclusividade administrativa e retorna o mesmo registro técnico. A rotina interna `_executar_diagnostico_sob_exclusividade` é um gerenciador de contexto. Seu chamador deve manter a exclusividade desde a entrada até o encerramento desse contexto. Assim, uma futura etapa administrativa pode usar a mesma sessão sem adquirir o mutex novamente.

A sessão oferece a tentativa, o resultado autenticado, o registro técnico e os dois recibos da persistência da chamada corrente. Ela só é aberta após a conferência dos dois recibos. A reserva é confirmada antes da criação do filho. A rotina gera o nonce localmente, mantém seus bytes em memória enquanto a sessão estiver aberta e guarda apenas o compromisso nos arquivos.

Os bloqueios de leitura do SQLite e da imagem permanecem abertos durante a sessão e são liberados antes do mutex. A revalidação exige sessão aberta, identidade e estado administrativo coerentes, publicação C.4 intacta, imagem e SQLite inalterados, ACLs administrativas e somente os dois documentos esperados em `health/`. Confere os hashes canônicos com os recibos da sessão e verifica novamente o compromisso com o nonce. A leitura documental continua disponível em separado.

Uma entrada `health` existente, inclusive vazia ou incompleta, impede a criação de outra tentativa. Um recibo inválido impede o prosseguimento. Arquivos visíveis após falha de sincronização ficam disponíveis para inspeção. Esta etapa mantém `DIAGNOSTICO_HOMOLOGADO = False`.

## Histórico do C.4

`publicacao_historica` identifica a seleção e os hashes verificados da imagem, seletor, inventário, manifesto, assinatura e evidência, ligados à sequência e ao hash do evento original `APPLICATION_PUBLISHED`. A inspeção exige consistência entre esse evento e a evidência, mesmo quando a ponta do diário está em outro estado. O campo exige que a cadeia C.4 e os artefatos continuem verificáveis na instalação.

`artefato` permanece reservado à publicação corrente autorizada, com `APPLICATION_PUBLISHED`, seletor `NEW` e manutenção coerente. Evidência física sem o evento correspondente pode ser inspecionada como evidência, com histórico administrativo ausente. A inspeção do C.4 continua sendo uma leitura.

## Limites da validação

Os ensaios de integração usam instalações fictícias e o supervisor simulado. O estado posterior usado nos testes é uma fixture do diário. A homologação do binário e do host em Windows elevado, das barreiras reais no volume NTFS e da interface `qwindows` continua pendente.

| Verificação | Resultado |
| --- | --- |
| Testes específicos de sessão e publicação | 108 passaram, 1 foi pulado |
| Regressões C.4, C.5C, C.5D.2 e C.5D.3 | 368 passaram, 15 foram pulados |
| Suíte completa em `tests/` | 1.755 passaram, 18 foram pulados |
| `pip check` e `git diff --check` | Passaram |
