# T60-C.5D.4.3.3-A — Contratos puros de confiança gráfica

O módulo `services/confianca_grafica_service.py` recebe os bytes dos documentos
destacados e devolve modelos imutáveis após a validação. A entrada de registro
recebe a raiz ativa provisionada independentemente, o piso inicial de sequência
e, após o provisionamento, o estado anterior autenticado. A entrada de atestado
recebe o resultado autenticado do registro e a identidade esperada da publicação,
com o inventário C.4 e o perfil e roteiro autorizados pelo chamador.

## Representação e assinaturas

- Todos os documentos usam JSON UTF-8 canônico T60, com LF final, campos fechados
  e profundidade máxima de oito contêineres. Atestado, assinatura do atestado,
  registro e envelope da raiz têm limites de 32, 2, 64 e 4 KiB, respectivamente.
- As mensagens Ed25519 são o domínio ASCII seguido de um byte NUL e dos bytes
  completos do documento, incluindo o LF. Os domínios são
  `Sistema-PDV:graphic-attestation:v1` e `Sistema-PDV:graphic-trust:v1`.
  O digest SHA-256 do documento cobre somente o JSON canônico com LF.
- O quórum exige duas assinaturas válidas de chaves distintas entre as três da
  configuração externa. Se o envelope contiver três assinaturas, todas precisam
  ser válidas. Identificadores e material público das chaves são distintos.
- O atestado organiza a identidade da versão em `build` e o ensaio em
  `windows`, `profile`, `qt_modules` e `checks`. A lista de módulos usa
  `{role, file}`, onde `file` e `build.image` usam `{path, size, sha256}`.
  `windows.resolutions` usa `{width, height}` e `windows.dependencies` usa
  `{dependency_id, version}`. `qt_platform` vale `windows` e o papel `qpa`
  referencia `qwindows.dll` no inventário autenticado. O ambiente comercial
  está vinculado pelo manifesto assinado C.4. O atestado identifica separadamente
  o ambiente Windows do ensaio.
- Listas ordenadas têm identidade única conforme o campo correspondente. Os
  resultados carregam `check_id` e `status`. Um resultado positivo exige
  todos os checks do perfil v1 em `PASS`.

## Fronteiras do contrato

A sequência e as revogações são verificadas contra o estado anterior entregue
pelo chamador. O resultado mantém os vínculos conhecidos de ID, emissor e
material público, inclusive quando uma chave sai de um registro intermediário.
Na primeira validação, `anterior=None` significa provisionamento independente.
Troca de raiz, persistência da sequência e recuperação são responsabilidades de
etapas posteriores. Arquivos locais restaurados em conjunto ultrapassam a
garantia desta validação.

O horário observado e o último UTC confirmado são entradas confiáveis. O módulo
aplica as janelas de 90 e 14 dias, a tolerância de 120 segundos na emissão e no
retrocesso e a expiração exclusiva, usando o maior dos dois horários para a
expiração. A seleção de uma fonte UTC e a conferência monotônica da sessão cabem
ao futuro integrador.

O perfil inicial descreve Windows 11 Pro 25H2, build 26200, x64 nativo e desktop
isolado interativo com ensaios a 100% e 150%. A regra que relaciona a revisão
Windows e o ambiente alvo aos valores ensaiados cabe à homologação e à futura
composição. O contrato `interface-qwindows` de C.5D.2 preserva sua interpretação
histórica. A rota C.5C continua transportando a execução técnica `offscreen`.
