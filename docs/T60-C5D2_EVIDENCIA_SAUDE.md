# T60-C.5D.2 — Contrato documental e persistência de saúde

O módulo `services/evidencia_saude_service.py` opera somente em `health/`, sob o diretório da operação identificado pelo UUID canônico. A inspeção recebe o vínculo esperado da publicação de uma fonte confiável. A comprovação de identidade administrativa, DACLs e mutex cabe ao futuro chamador. O módulo não depende da execução do supervisor e não lê nem atualiza o diário, o estado corrente ou a manutenção.

## Documentos v1

Todos os documentos usam JSON UTF-8 canônico do T60 com chaves ordenadas, separadores compactos e um único LF final. O hash cobre esses bytes. Os modelos exigem as chaves exatas, inclusive as aninhadas. Booleanos e inteiros têm tipos distintos. UUIDs são não nulos na forma canônica com hífens e letras minúsculas. Hashes usam SHA-256 em hexadecimal minúsculo. Instantes UTC usam a forma ISO 8601 canônica com `+00:00`.

| Documento | Limite | Vínculo |
| --- | --- | --- |
| `health-attempt.json` | 16 KiB | UUID da tentativa, operação, instalação, produto, ambiente, pacote, build, manifesto e assinatura, seletor e inventário, evento e evidência C.4, schema estrutural, imagem e política. Persiste apenas o compromisso SHA-256 dos 32 bytes do nonce. |
| `health-run.json` | 8 KiB | Identidade e hash da tentativa, mesmo compromisso do nonce, mesma política e imagem, versão do protocolo, identidade do supervisor e filho, tempos e verificações. Exige saída zero e Job vazio. |
| `health-evidence.json` | 4 KiB | Identidade e hash da tentativa, hash da execução, política idêntica e instante de validação. |
| `health-failure.json` | 4 KiB | Identidade e hash da tentativa, hash da execução quando registrada, fase, código enumerado e instante da falha. |

O registro da execução mede a imagem por SHA-256, dispositivo, identificador de arquivo e tamanho. Os documentos excluem dados comerciais, caminhos absolutos, texto livre de erro, credenciais e handles IPC. A verificação do testemunho do nonce recebe os bytes em memória. A inspeção em disco compara os compromissos e as referências.

As políticas documentais v1 `tecnica-offscreen` e `interface-qwindows` exigem conjuntos exatos de verificações e a plataforma Qt correspondente. A aceitação de uma estrutura `qwindows` pelo validador estabelece apenas seu formato. A execução comercial depende de homologação e integração em etapa própria.

## Escrita e inspeção

`reservar_tentativa_saude` cria `health/` exclusivamente. Um diretório vazio, nome conflitante ou qualquer outro resíduo nessa posição impede uma nova reserva. `publicar_artefato_saude` valida a cadeia e publica apenas um documento compatível com os que já existem. A exclusividade administrativa entre chamadas cabe ao chamador. A criação de diretório e a movimentação do arquivo protegem contra colisões de nomes no armazenamento.

Cada escrita usa temporário exclusivo no mesmo diretório, `flush`, `fsync`, conferência do temporário, `MoveFileExW` sem substituição, sincronização de volume NTFS e releitura do destino e da cadeia. O destino nunca é criado como hardlink. A ocorrência de falha retorna a etapa sem comprovante. Um temporário ou destino que já exista após a falha é preservado. A barreira real de volume precisa ser comprovada em Windows elevado e NTFS local. [MoveFileExW](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-movefileexw) · [FlushFileBuffers](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-flushfilebuffers)

`inspecionar_artefatos_saude` classifica ausência, reserva incompleta, tentativa sem execução, execução sem evidência, evidência íntegra, falha ou incompatibilidade. `TENTATIVA_SEM_EXECUCAO` significa ausência de registro técnico. Uma interrupção antes da escrita desse registro também tem essa aparência. Temporários reconhecidos impedem uma conclusão documental positiva. Arquivos inesperados, documentos órfãos, referências divergentes e coexistência de evidência com falha são incompatíveis. Uma evidência legível após falha de sincronização pode estar estruturalmente íntegra e ainda assim carecer do comprovante retornado pela escrita. A inspeção é documental e não reconstrói esse comprovante.
