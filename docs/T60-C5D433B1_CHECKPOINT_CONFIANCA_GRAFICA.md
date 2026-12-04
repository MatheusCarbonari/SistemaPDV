# T60-C.5D.4.3.3-B1 — Leitura do checkpoint de confiança gráfica

O B1 recebe em memória os bytes do checkpoint, a identidade esperada, a configuração canônica da raiz provisionada e o segredo HMAC identificado. O chamador é responsável pela procedência dessas entradas. O módulo oferece codificação autenticada em memória e inspeção documental. O armazenamento e a autoridade de horário pertencem às etapas posteriores.

O envelope v1 contém `payload` e `hmac_sha256`. O selo usa HMAC-SHA-256 sobre o domínio ASCII `Sistema-PDV:graphic-trust-checkpoint:v1`, um byte NUL e o payload canônico com LF. O payload vincula instalação, produto, ambiente, identificador do segredo e SHA-256 dos bytes canônicos da configuração da raiz. O codec reutiliza a representação T60 de JSON UTF-8, a profundidade máxima de oito contêineres e os instantes canônicos do contrato gráfico com sufixo `+00:00`. A configuração tem limite de 4 KiB e o checkpoint de 1 MiB. Os documentos assinados preservam os limites gráficos de 64 e 4 KiB antes da codificação Base64. Cada snapshot admite até 1.024 identidades acumuladas.

- `initial` contém referências nulas para confirmado e pendência.
- `confirmed` contém o snapshot confirmado com os bytes assinados, sequência, digest, histórico de identidades e os instantes da validação original.
- `pending` conserva o confirmado, quando houver, e um candidato identificado por UUID. A leitura valida o primeiro candidato no piso provisionado e os sucessores ordinários na sequência imediatamente seguinte, com revogações cumulativas e preservação dos vínculos históricos.
- `incompatible` é classificação de inspeção para dados ausentes ou inválidos e nunca é aceito como estado persistido.

A leitura verifica novamente as assinaturas usando os parâmetros de horário históricos autenticados pelo HMAC. Os vínculos de emissores presentes no registro são confrontados com o histórico acumulado. Vínculos removidos do registro vigente dependem da autenticidade do checkpoint e, quando o predecessor está disponível no pendente, da sucessão validada entre os dois snapshots.

A interface temporal retorna uma prova já verificada para a identidade, finalidade e desafio da sessão, com UTC, incerteza e limite monotônico de uso, ou indica indisponibilidade. A inspeção ignora o relógio corrente e não produz recibo de persistência nem autorização comercial. Uma imagem antiga e íntegra do estado local pode validar documentalmente após restauração integral. A recuperação autenticada tem contrato próprio em B3.
