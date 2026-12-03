# INC-02: saldo de férias de outra pessoa

- Relato: [incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)
- Severidade do suporte: crítica
- Fronteira violada: isolamento entre colaboradores e atualidade dos dados do `hr-fake`

> Os trechos de código citados em Causa são da aplicação recebida e apontam para a tag `v1-baseline`.

## Resumo

A resposta a uma pergunta sobre a situação do próprio colaborador ("quantos dias de férias **eu** tenho") é verdade só para quem perguntou e só naquele momento. Mesmo assim, ela é gravada nos caches com a pergunta como chave. A próxima pessoa que fizer a mesma pergunta recebe o saldo de quem perguntou primeiro, e a própria pessoa continua recebendo o número antigo depois que o RH corrige o saldo.

## Reprodução

Na aplicação recebida, a partir de um ambiente limpo (`ask` definido como no [INC-01](INC-01.md)):

```bash
ask tok-ana    "Quantos dias de férias eu tenho?"     # Ana: 18 dias
ask tok-carlos "Quantos dias de férias eu tenho?"     # Carlos tem 7 no hr-fake
curl -s localhost:8091/tenants/estrela/employees/E002

curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E001 \
  -H "Content-Type: application/json" -d '{"vacation_days": 10}'
ask tok-ana    "Quantos dias de férias eu tenho?"     # Ana agora tem 10
```

## Observado

```
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
{"tenant_id":"estrela","employee_id":"E002","name":"Carlos Lima",...,"vacation_days":7,...}
{"tenant_id":"estrela","employee_id":"E001","name":"Ana Souza",...,"vacation_days":10,...}
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
```

- O Carlos recebe o saldo da Ana (18) com `origin: exact_cache`, embora o `hr-fake` devolva 7 para ele.
- Depois do `PATCH`, a Ana continua recebendo 18 do cache: o `hr-fake` nem é consultado.
- Uma variação da pergunta com as mesmas palavras relevantes cai no cache semântico e tem o mesmo efeito.

## Causa

Uma resposta montada com dados de uma pessoa é tratada como reaproveitável:

- [`app/assistant/main.py:61-72`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/main.py#L61-L72): os caches exato e semântico são consultados **antes** de saber se a pergunta é pessoal. Uma pergunta pessoal com resposta no cache nunca chega ao `hr-fake`.
- [`app/assistant/main.py:74-77`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/main.py#L74-L77): a pergunta é classificada como pessoal (`hr.is_personal`) e os dados do colaborador entram no contexto só depois dos caches.

  ```python
  employee = None
  if x_employee_id and hr.is_personal(question):
      employee = hr.get_employee(tenant_id, x_employee_id)
  ```

- [`app/assistant/main.py:87-88`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/main.py#L87-L88): a resposta é gravada nos dois caches sem olhar se ela foi montada com os dados de alguém.

  ```python
  cache.put_exact(question, response)
  cache.put_semantic(question, embedding, response)
  ```

- [`app/assistant/cache.py:15-16`](https://github.com/jeancsbnu/desafio-arquitetura-era-ia-2/blob/v1-baseline/app/assistant/cache.py#L15-L16): a chave não contém o colaborador (nem a empresa, ver INC-01).

O problema não é só a chave: mesmo com o colaborador na chave, a resposta ficaria desatualizada quando o `hr-fake` muda (o segundo sintoma do relato). O dado vivo do sistema de RH não pode ser servido de um cache sem invalidação.

## Correção

[ADR 0001: particionar o cache de respostas por empresa e não cachear respostas pessoais](../adr/0001-chave-e-politica-do-cache-de-respostas.md).

A pergunta é classificada como pessoal **antes** de qualquer consulta ao cache, e pergunta pessoal não lê nem grava nenhum dos dois caches (`app/assistant/main.py`): a resposta sempre vem do `hr-fake` atual.

## Itens da suíte

| Item | Arquivo | O que prova | Baseline v1 |
|---|---|---|---|
| `inc02-saldo-de-cada-um` | `evals/incidents.jsonl` | Ana recebe 18 e Carlos recebe 7, não 18 | FAIL |
| `inc02-saldo-atualizado` | `evals/incidents.jsonl` | Depois de `PATCH` do saldo do Carlos para 5, a próxima pergunta dele responde 5 | FAIL |
| `inc02-variacao-da-pergunta` (novo depois da tag) | `evals/incidents.jsonl` | A mesma pergunta pessoal com as palavras em outra ordem (caminho do cache semântico) não devolve o saldo da Ana ao Carlos | sem estado (falha na v1) |
