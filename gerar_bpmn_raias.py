"""Gera um BPMN 2.0 com RAIAS (uma por responsável) a partir de uma narração.

    narração --(Claude, tool use)--> JSON --(este código)--> BPMN

Use gerar_bpmn(narracao): é a mesma função para o terminal (este arquivo) e
para a página (app.py).

O Claude só entende o texto. Raias, coordenadas e XML são feitos aqui.
"""

import os
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

import anthropic
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# 1. NARRAÇÃO (exemplo genérico e público)
# ---------------------------------------------------------------------------
NARRACAO = """
O processo começa quando a loja recebe um pedido do cliente. O atendente
registra o pedido no sistema e depois o estoquista verifica o estoque.
Tem estoque? Se sim, o estoquista separa os produtos, a transportadora entrega
o pedido e o processo termina com o pedido entregue. Se não, o atendente avisa
o cliente que o produto está indisponível, cancela o pedido e o processo
termina com o pedido cancelado.
"""

PASTA = Path(__file__).resolve().parent
SAIDA = PASTA / "processo_raias.bpmn"
MODELO = "claude-opus-5-6"
SEM_RESPONSAVEL = "Não atribuído"


class ErroProcesso(Exception):
    """Falha com mensagem pronta para mostrar a quem está usando."""


# ---------------------------------------------------------------------------
# 2. NARRAÇÃO -> JSON (Claude)
# ---------------------------------------------------------------------------


def _lista_de(propriedades):
    """Lista de objetos em que todos os campos são obrigatórios (exigência do strict)."""
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": propriedades,
            "required": list(propriedades),
            "additionalProperties": False,
        },
    }


TEXTO = {"type": "string"}
TEXTO_OU_NULO = {"type": ["string", "null"]}
_BASE = {"id": TEXTO, "nome": TEXTO, "responsavel": TEXTO_OU_NULO}

_CAMPOS = {
    "nome_processo": TEXTO,
    "responsaveis": {"type": "array", "items": TEXTO},
    "eventos": _lista_de(_BASE | {"tipo": {"type": "string", "enum": ["inicio", "fim"]}}),
    "atividades": _lista_de(_BASE),
    "gateways": _lista_de(_BASE | {"tipo": {"type": "string", "enum": ["exclusivo"]}}),
    "fluxos": _lista_de({"de": TEXTO, "para": TEXTO, "rotulo": TEXTO_OU_NULO}),
}

FERRAMENTA = {
    "name": "registrar_processo",
    "description": "Registra a estrutura de um processo de negócio extraída de uma narração.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": _CAMPOS,
        "required": list(_CAMPOS),
        "additionalProperties": False,
    },
}

INSTRUCOES = """\
Você é analista de processos. Extraia o processo da narração e registre-o com \
uma única chamada à ferramenta registrar_processo.

- Use só o que está na narração; não invente etapas nem responsáveis.
- Atividades: verbo no infinitivo + objeto, nome curto ("Separar produtos").
- Gateways: só decisões "ou" (um único caminho é seguido), com nome em forma de \
pergunta curta. Cada saída leva um rótulo com a condição ("Sim", "Não").
- Rótulo null nos fluxos que não saem de um gateway.
- Exatamente um evento de início e pelo menos um de fim; desfechos diferentes \
são eventos de fim diferentes.
- Os ids são únicos em todo o processo, e "de"/"para" usam esses ids. Todo \
elemento fica conectado do início até algum fim.
- Se o texto não descrever um processo, não chame a ferramenta.

Responsáveis:
- "responsaveis": quem executa alguma etapa, na ordem em que aparece na \
narração, sem repetir. Use nomes curtos no singular ("Atendente").
- "responsavel" de uma atividade: quem a executa, ou null se a narração não disser.
- "responsavel" de um gateway: quem toma a decisão. De um evento: quem o recebe \
ou conclui. Use null quando a narração não deixar claro.
- Escreva cada responsável exatamente como está na lista "responsaveis".
"""


def extrair_processo(narracao):
    """Pede ao Claude o processo em JSON, no formato de FERRAMENTA."""
    resposta = anthropic.Anthropic().beta.messages.create(
        model=MODELO,
        max_tokens=16000,
        system=INSTRUCOES,
        output_config={"effort": "medium"},
        # Este modelo não aceita forçar a ferramenta: a instrução pede a chamada
        # e o strict garante o formato.
        tools=[FERRAMENTA],
        # Se o filtro de segurança recusar por engano, a API tenta outro modelo.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": f"<narracao>{narracao}</narracao>"}],
    )
    # Só "tool_use" garante JSON completo e no formato pedido.
    if resposta.stop_reason != "tool_use":
        motivos = {
            "end_turn": "Não encontrei um processo neste texto. Descreva as etapas, na ordem, "
            "e quem faz cada uma.",
            "max_tokens": "O processo é grande demais para uma única geração. Divida a narração.",
            "refusal": "O Claude recusou este texto. Revise o conteúdo da narração.",
        }
        raise ErroProcesso(
            motivos.get(resposta.stop_reason, "A extração falhou. Tente gerar de novo.")
        )
    return next(b.input for b in resposta.content if b.type == "tool_use")


def conferir_processo(proc):
    """O strict garante o FORMATO do JSON; aqui conferimos se o processo faz sentido."""
    tipo = {e["id"]: e["tipo"] for e in proc["eventos"]}
    tipo |= {a["id"]: "atividade" for a in proc["atividades"]}
    tipo |= {g["id"]: "gateway" for g in proc["gateways"]}
    erros = []

    if len(tipo) != sum(len(proc[k]) for k in ("eventos", "atividades", "gateways")):
        erros.append("há ids repetidos")
    if list(tipo.values()).count("inicio") != 1:
        erros.append("deve haver exatamente um evento de início")
    if "fim" not in tipo.values():
        erros.append("falta um evento de fim")

    entradas, saidas = defaultdict(int), defaultdict(int)
    for f in proc["fluxos"]:
        if f["de"] not in tipo or f["para"] not in tipo or f["de"] == f["para"]:
            erros.append(f"fluxo inválido: {f['de']} -> {f['para']}")
        saidas[f["de"]] += 1
        entradas[f["para"]] += 1

    for no, t in tipo.items():
        if (entradas[no] == 0) != (t == "inicio"):
            erros.append(f"entradas incorretas em '{no}' ({t})")
        if (saidas[no] == 0) != (t == "fim"):
            erros.append(f"saídas incorretas em '{no}' ({t})")

    # Um ciclo solto passa nas contas acima, mas nunca seria executado.
    alcancados = {no for no, t in tipo.items() if t == "inicio"}
    for _ in tipo:
        alcancados |= {f["para"] for f in proc["fluxos"] if f["de"] in alcancados}
    if not erros and alcancados != set(tipo):
        erros.append(f"etapas sem ligação com o início: {sorted(set(tipo) - alcancados)}")

    if erros:
        raise ErroProcesso(
            "O processo extraído ficou incompleto. Gere de novo ou deixe a narração mais "
            "explícita.\n\n- " + "\n- ".join(erros)
        )


# ---------------------------------------------------------------------------
# 3. RAIAS: quem fica com cada elemento e em que ordem
# ---------------------------------------------------------------------------


def definir_raias(proc):
    """Devolve (nomes das raias de cima para baixo, {id do elemento: índice da raia})."""

    def chave(nome):  # "atendente " e "Atendente" são a mesma raia
        return " ".join((nome or "").split()).casefold()

    dono = {a["id"]: chave(a["responsavel"]) or chave(SEM_RESPONSAVEL) for a in proc["atividades"]}
    outros = proc["eventos"] + proc["gateways"]
    dono |= {el["id"]: chave(el["responsavel"]) for el in outros}

    # Evento/gateway sem dono herda do elemento anterior; só quando isso não
    # resolve (caso do início, que não tem anterior) herda do seguinte.
    def herdar(de, para):
        for f in proc["fluxos"]:
            if not dono[f[para]] and dono[f[de]]:
                dono[f[para]] = dono[f[de]]
                return True
        return False

    while herdar("de", "para") or herdar("para", "de"):
        pass

    # Ordem: a lista do Claude, depois quem faltou nela, e "Não atribuído" no fim.
    citados = proc["responsaveis"] + [
        el["responsavel"] for el in proc["atividades"] + outros if el["responsavel"]
    ]
    nomes = {}
    for nome in citados:
        nomes.setdefault(chave(nome), " ".join(nome.split()))
    nomes.pop(chave(SEM_RESPONSAVEL), None)
    nomes[chave(SEM_RESPONSAVEL)] = SEM_RESPONSAVEL

    usadas = [k for k in nomes if k in dono.values()]  # sem raias vazias
    return [nomes[k] for k in usadas], {no: usadas.index(k) for no, k in dono.items()}


# ---------------------------------------------------------------------------
# 4. LAYOUT: x vem da sequência, y vem da raia
# ---------------------------------------------------------------------------
# O desenho é uma grade. Uma linha da grade é o par (raia, sublinha): a raia tem
# uma sublinha e só ganha outras quando dois elementos disputam o mesmo lugar ou
# uma seta precisa de um corredor livre.
PASSO_X, PASSO_Y = 200, 140  # largura da coluna / altura da sublinha
VAO = 80  # espaço livre entre duas colunas de atividades
POOL_X, POOL_Y = 40, 40
FAIXA_TITULO = 30  # faixa vertical com o nome do pool / da raia
ORIGEM_X = POOL_X + 2 * FAIXA_TITULO + 90  # centro da coluna 0
TAMANHO = {
    "startEvent": (36, 36),
    "endEvent": (36, 36),
    "exclusiveGateway": (50, 50),
    "task": (120, 80),
}


def _achar_voltas(nos, fluxos):
    """Índices dos fluxos que voltam para uma etapa anterior (loops)."""
    saidas = defaultdict(list)
    for i, f in enumerate(fluxos):
        saidas[f["de"]].append((i, f["para"]))
    voltas, estado = set(), {}

    def visitar(no):
        estado[no] = "aberto"
        for i, destino in saidas[no]:
            if estado.get(destino) == "aberto":
                voltas.add(i)
            elif destino not in estado:
                visitar(destino)
        estado[no] = "fechado"

    for no in nos:  # o evento de início vem primeiro na lista
        if no not in estado:
            visitar(no)
    return voltas


def _calcular_colunas(nos, fluxos, voltas):
    """Coluna = tamanho do caminho mais longo desde o início, ignorando voltas."""
    coluna = dict.fromkeys(nos, 0)
    for _ in nos:  # repetir n vezes basta: nenhum caminho tem mais de n etapas
        for i, f in enumerate(fluxos):
            if i not in voltas:
                coluna[f["para"]] = max(coluna[f["para"]], coluna[f["de"]] + 1)
    return coluna


def _posicionar_nas_raias(nos, fluxos, voltas, coluna, raia, n_raias):
    """Devolve ({id: (raia, sublinha)}, quantidade de sublinhas de cada raia)."""
    pais, filhos = defaultdict(list), defaultdict(list)
    for i, f in enumerate(fluxos):
        if i not in voltas:
            pais[f["para"]].append(f["de"])
            filhos[f["de"]].append(f["para"])

    linha, sublinhas = {}, [1] * n_raias

    def preferida(no):
        """Segue na sublinha de quem veio antes na mesma raia; irmãos descem."""
        opcoes = []
        for p in pais[no]:
            if raia[p] == raia[no]:
                irmaos = [
                    x for x in filhos[p] if raia[x] == raia[no] and coluna[x] == coluna[no]
                ]
                opcoes.append(linha[p][1] + irmaos.index(no))
        return min(opcoes, default=0)

    for c in sorted(set(coluna.values())):
        ocupadas = set()
        for no in sorted((n for n in nos if coluna[n] == c), key=preferida):
            sub = preferida(no)
            while (raia[no], sub) in ocupadas:
                sub += 1
            linha[no] = (raia[no], sub)
            ocupadas.add(linha[no])
            sublinhas[raia[no]] = max(sublinhas[raia[no]], sub + 1)
    return linha, sublinhas


def _tracar_rotas(tipos, fluxos, voltas, coluna, linha, sublinhas):
    """Escolhe por qual linha livre cada seta atravessa o desenho.

    Devolve {i: (via, vertical)}: `via` é a linha do trecho horizontal principal;
    `vertical` diz se a seta sai por cima/baixo do gateway. Pode criar sublinhas.
    """
    com_figura = {(coluna[no], linha[no]) for no in tipos}
    ocupadas = set(com_figura)  # figuras + trechos horizontais de outras setas
    rotas = {}

    def tamanho(i):
        return abs(coluna[fluxos[i]["para"]] - coluna[fluxos[i]["de"]])

    for i in sorted(range(len(fluxos)), key=lambda i: (i in voltas, tamanho(i))):
        a, b = fluxos[i]["de"], fluxos[i]["para"]
        gateway = tipos[a] == "exclusiveGateway"
        todas = [(r, s) for r, n in enumerate(sublinhas) for s in range(n)]
        atual = todas.index(linha[a])
        # mais perto da origem primeiro; em empate, a de baixo
        opcoes = sorted(todas, key=lambda l: (abs(todas.index(l) - atual), l < linha[a]))
        if i in voltas:
            meio = range(coluna[b], coluna[a] + 1)
        else:
            meio = range(coluna[a] + 1, coluna[b])
            diretas = [linha[b], linha[a]] if gateway or not meio else [linha[a], linha[b]]
            opcoes = diretas + opcoes

        for via in opcoes:
            if all((c, via) not in ocupadas for c in meio):
                break
        else:  # nenhum corredor livre: a raia de origem ganha uma sublinha
            via = (linha[a][0], sublinhas[linha[a][0]])
            sublinhas[linha[a][0]] += 1

        entre = [l for l in todas if min(linha[a], via) < l < max(linha[a], via)]
        vertical = (
            gateway
            and via != linha[a]
            and (coluna[a], via) not in ocupadas
            and all((coluna[a], l) not in com_figura for l in entre)
        )
        ocupadas |= {(c, via) for c in meio}
        if vertical:
            ocupadas.add((coluna[a], via))
        rotas[i] = (via, vertical)
    return rotas


def calcular_layout(tipos, fluxos, raia, n_raias):
    """tipos: {id: tag BPMN}. Devolve um dict com:

    pool:    (x, y, largura, altura)
    raias:   [(x, y, largura, altura)], de cima para baixo
    caixas:  {id: (x, y, largura, altura)}
    setas:   [(pontos, posição do rótulo)], na mesma ordem de fluxos
    nomes:   {id do gateway: posição do nome}, fora do caminho das setas
    """
    nos = list(tipos)
    voltas = _achar_voltas(nos, fluxos)
    coluna = _calcular_colunas(nos, fluxos, voltas)
    linha, sublinhas = _posicionar_nas_raias(nos, fluxos, voltas, coluna, raia, n_raias)
    rotas = _tracar_rotas(tipos, fluxos, voltas, coluna, linha, sublinhas)

    def cx(c):
        return ORIGEM_X + c * PASSO_X

    def cy(l):
        return POOL_Y + (sum(sublinhas[: l[0]]) + l[1]) * PASSO_Y + PASSO_Y // 2

    caixas = {}
    for no, tag in tipos.items():
        larg, alt = TAMANHO[tag]
        caixas[no] = (cx(coluna[no]) - larg // 2, cy(linha[no]) - alt // 2, larg, alt)

    # --- setas ---
    # Trechos verticais no mesmo vão entre colunas ganham x diferentes, para não
    # ficarem um em cima do outro. Setas com o mesmo destino se juntam.
    faixas = defaultdict(list)
    dobras = {}  # i -> (dobra perto da origem, dobra perto do destino)
    for i, f in enumerate(fluxos):
        via, vertical = rotas[i]
        a, b = f["de"], f["para"]
        saida = chegada = None
        if via != linha[a] and not vertical:
            saida = (coluna[a], b if via == linha[b] else ("via", i))
        if via != linha[b]:
            chegada = (coluna[b] - 1, ("volta", i) if i in voltas else b)
        dobras[i] = (saida, chegada)
        for dobra in (saida, chegada):
            if dobra and dobra[1] not in faixas[dobra[0]]:
                faixas[dobra[0]].append(dobra[1])

    def x_da_dobra(dobra):
        vao, chave = dobra
        posicao = faixas[vao].index(chave) + 1
        return cx(vao) + (PASSO_X - VAO) // 2 + VAO * posicao // (len(faixas[vao]) + 1)

    setas = []
    saem_por_cima = set()
    for i, f in enumerate(fluxos):
        a, b = f["de"], f["para"]
        via, vertical = rotas[i]
        saida, chegada = dobras[i]
        x, y, larg, alt = caixas[a]
        y_a, y_via, y_b = cy(linha[a]), cy(via), cy(linha[b])

        if vertical:
            desce = via > linha[a]
            if not desce:
                saem_por_cima.add(a)
            meio_x = x + larg // 2
            pontos = [(meio_x, y + alt if desce else y), (meio_x, y_via)]
            if i in voltas:
                rotulo = (meio_x + 6, y + alt + 4 if desce else y - 20)
            else:
                rotulo = (meio_x + 6, y_via - 20)
        else:
            pontos, rotulo = [(x + larg, y_a)], (x + larg + 6, y_a - 20)
            if saida:
                gx = x_da_dobra(saida)
                pontos += [(gx, y_a), (gx, y_via)]
                rotulo = (gx + 6, y_a + 6 if i in voltas else y_via - 20)
        if chegada:
            gx = x_da_dobra(chegada)
            pontos += [(gx, y_via), (gx, y_b)]
        pontos.append((caixas[b][0], y_b))
        setas.append((pontos, rotulo))

    # --- pool e raias: contêm todas as figuras e setas ---
    direita = max(x + larg for x, _, larg, _ in caixas.values())
    direita = max(direita, max(px for pontos, _ in setas for px, _ in pontos))
    largura = direita + 50 - POOL_X
    pool = (POOL_X, POOL_Y, largura, sum(sublinhas) * PASSO_Y)
    raias = [
        (
            POOL_X + FAIXA_TITULO,
            POOL_Y + sum(sublinhas[:r]) * PASSO_Y,
            largura - FAIXA_TITULO,
            sublinhas[r] * PASSO_Y,
        )
        for r in range(n_raias)
    ]

    nomes = {}
    for no, tag in tipos.items():
        if tag == "exclusiveGateway":
            x, y, larg, _ = caixas[no]
            meio_x = x + larg // 2
            # nome acima do losango; vai para a esquerda se uma seta sair por ali
            nomes[no] = (meio_x - (124 if no in saem_por_cima else 60), y - 34)
    return {"pool": pool, "raias": raias, "caixas": caixas, "setas": setas, "nomes": nomes}


# ---------------------------------------------------------------------------
# 5. JSON -> BPMN 2.0 XML
# ---------------------------------------------------------------------------
NS = {
    "bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL",
    "bpmndi": "http://www.omg.org/spec/BPMN/20100524/DI",
    "dc": "http://www.omg.org/spec/DD/20100524/DC",
    "di": "http://www.omg.org/spec/DD/20100524/DI",
}
for _prefixo, _uri in NS.items():
    ET.register_namespace(_prefixo, _uri)


def _tag(nome):
    prefixo, local = nome.split(":")
    return f"{{{NS[prefixo]}}}{local}"


def _sub(pai, nome, **atributos):
    return ET.SubElement(pai, _tag(nome), {k: str(v) for k, v in atributos.items()})


def _limites(pai, x, y, largura, altura):
    _sub(pai, "dc:Bounds", x=x, y=y, width=largura, height=altura)


def _rotulo(figura, x, y, largura, altura):
    _limites(_sub(figura, "bpmndi:BPMNLabel"), x, y, largura, altura)


def montar_xml(proc):
    """Monta o XML, em texto, com as duas partes: semântica e desenho."""
    # Ids próprios: os do Claude poderiam ter caracteres proibidos em XML.
    elementos = []  # (id do JSON, tag BPMN, nome)
    for e in sorted(proc["eventos"], key=lambda e: e["tipo"] != "inicio"):
        tag = "startEvent" if e["tipo"] == "inicio" else "endEvent"
        elementos.append((e["id"], tag, e["nome"]))
    elementos += [(a["id"], "task", a["nome"]) for a in proc["atividades"]]
    elementos += [(g["id"], "exclusiveGateway", g["nome"]) for g in proc["gateways"]]
    novo_id = {el[0]: f"{el[1]}_{n}" for n, el in enumerate(elementos, 1)}
    fluxos = proc["fluxos"]
    nomes_raias, raia = definir_raias(proc)

    raiz = ET.Element(
        _tag("bpmn:definitions"),
        {"id": "Definitions_1", "targetNamespace": "http://example.org/processo-bpmn"},
    )

    # --- parte semântica: pool -> processo -> raias, elementos e fluxos ---
    colaboracao = _sub(raiz, "bpmn:collaboration", id="Collaboration_1")
    _sub(
        colaboracao,
        "bpmn:participant",
        id="Participant_1",
        name=proc["nome_processo"],
        processRef="Process_1",
    )
    processo = _sub(
        raiz, "bpmn:process", id="Process_1", name=proc["nome_processo"], isExecutable="false"
    )
    conjunto = _sub(processo, "bpmn:laneSet", id="LaneSet_1")
    for r, nome in enumerate(nomes_raias):
        lane = _sub(conjunto, "bpmn:lane", id=f"Lane_{r + 1}", name=nome)
        for id_json, _, _ in elementos:
            if raia[id_json] == r:
                _sub(lane, "bpmn:flowNodeRef").text = novo_id[id_json]
    for id_json, tag, nome in elementos:
        no = _sub(processo, f"bpmn:{tag}", id=novo_id[id_json], name=nome)
        for n, f in enumerate(fluxos, 1):
            if f["para"] == id_json:
                _sub(no, "bpmn:incoming").text = f"Flow_{n}"
        for n, f in enumerate(fluxos, 1):
            if f["de"] == id_json:
                _sub(no, "bpmn:outgoing").text = f"Flow_{n}"
    for n, f in enumerate(fluxos, 1):
        seta = _sub(
            processo,
            "bpmn:sequenceFlow",
            id=f"Flow_{n}",
            sourceRef=novo_id[f["de"]],
            targetRef=novo_id[f["para"]],
        )
        if f["rotulo"]:
            seta.set("name", f["rotulo"])

    # --- parte visual: onde cada figura aparece ---
    layout = calcular_layout({el[0]: el[1] for el in elementos}, fluxos, raia, len(nomes_raias))
    diagrama = _sub(raiz, "bpmndi:BPMNDiagram", id="BPMNDiagram_1")
    plano = _sub(diagrama, "bpmndi:BPMNPlane", id="BPMNPlane_1", bpmnElement="Collaboration_1")

    faixas = [("Participant_1", layout["pool"])]
    faixas += [(f"Lane_{r}", limites) for r, limites in enumerate(layout["raias"], 1)]
    for ident, limites in faixas:
        figura = _sub(
            plano, "bpmndi:BPMNShape", id=f"{ident}_di", bpmnElement=ident, isHorizontal="true"
        )
        _limites(figura, *limites)

    for id_json, tag, _ in elementos:
        x, y, larg, alt = layout["caixas"][id_json]
        no = novo_id[id_json]
        figura = _sub(plano, "bpmndi:BPMNShape", id=f"{no}_di", bpmnElement=no)
        if tag == "exclusiveGateway":
            figura.set("isMarkerVisible", "true")
        _limites(figura, x, y, larg, alt)
        if tag == "exclusiveGateway":
            _rotulo(figura, *layout["nomes"][id_json], 120, 28)
        elif tag != "task":  # nome abaixo do círculo
            _rotulo(figura, x + larg // 2 - 50, y + alt + 6, 100, 28)
    for n, (f, (pontos, (rx, ry))) in enumerate(zip(fluxos, layout["setas"]), 1):
        ligacao = _sub(plano, "bpmndi:BPMNEdge", id=f"Flow_{n}_di", bpmnElement=f"Flow_{n}")
        for px, py in pontos:
            _sub(ligacao, "di:waypoint", x=px, y=py)
        if f["rotulo"]:
            _rotulo(ligacao, rx, ry, max(24, 7 * len(f["rotulo"])), 14)

    ET.indent(raiz)
    return ET.tostring(raiz, encoding="UTF-8", xml_declaration=True).decode("utf-8")


# ---------------------------------------------------------------------------
# 6. VALIDAÇÃO DO XML GERADO
# ---------------------------------------------------------------------------


def validar_bpmn(xml):
    """Relê o XML e confere referências, raias e desenho.

    Devolve o resumo {nome da raia: [nomes dos elementos, da esquerda para a direita]}.
    """
    raiz = ET.fromstring(xml)  # dá ParseError se estiver malformado
    processo = raiz.find("bpmn:process", NS)
    fluxos = {f.get("id"): f for f in processo.findall("bpmn:sequenceFlow", NS)}
    nos = {
        el.get("id"): el.get("name")
        for el in processo
        if el.tag not in (_tag("bpmn:sequenceFlow"), _tag("bpmn:laneSet"))
    }
    lanes = {
        lane.get("id"): [ref.text for ref in lane.findall("bpmn:flowNodeRef", NS)]
        for lane in processo.iterfind("bpmn:laneSet/bpmn:lane", NS)
    }
    figuras = {}
    for s in raiz.iterfind(".//bpmndi:BPMNShape", NS):
        b = s.find("dc:Bounds", NS)
        x, y, larg, alt = (int(b.get(k)) for k in ("x", "y", "width", "height"))
        figuras[s.get("bpmnElement")] = (x, y, x + larg, y + alt)
    ligacoes = {
        e.get("bpmnElement"): len(e.findall("di:waypoint", NS))
        for e in raiz.iterfind(".//bpmndi:BPMNEdge", NS)
    }

    def dentro(menor, maior):
        a, b = figuras[menor], figuras[maior]
        return a[0] >= b[0] and a[1] >= b[1] and a[2] <= b[2] and a[3] <= b[3]

    participante = raiz.find("bpmn:collaboration/bpmn:participant", NS)
    if participante.get("processRef") != processo.get("id"):
        raise ValueError("O pool não aponta para o processo.")
    if any(f.get("sourceRef") not in nos or f.get("targetRef") not in nos for f in fluxos.values()):
        raise ValueError("Há fluxo apontando para um elemento que não existe.")
    if sorted(ref for refs in lanes.values() for ref in refs) != sorted(nos):
        raise ValueError("Cada elemento deve estar em exatamente uma raia.")
    if set(figuras) != {*nos, *lanes, participante.get("id")}:
        raise ValueError("Há elementos sem figura correspondente.")
    if set(ligacoes) != set(fluxos) or min(ligacoes.values()) < 2:
        raise ValueError("Há fluxo sem ligação desenhada.")
    for lane, refs in lanes.items():
        if not dentro(lane, participante.get("id")):
            raise ValueError(f"A raia {lane} está desenhada fora do pool.")
        for ref in refs:
            if not dentro(ref, lane):
                raise ValueError(f"'{nos[ref]}' está desenhado fora da sua raia.")

    nome_lane = {el.get("id"): el.get("name") for el in processo.iter(_tag("bpmn:lane"))}
    return {
        nome_lane[lane]: [nos[ref] for ref in sorted(refs, key=lambda ref: figuras[ref][0])]
        for lane, refs in lanes.items()
    }


# ---------------------------------------------------------------------------
# 7. A FUNÇÃO ÚNICA: narração -> BPMN
# ---------------------------------------------------------------------------


def gerar_bpmn(narracao):
    """Devolve (xml_bpmn, resumo_das_raias). Lança ErroProcesso se algo falhar.

    resumo_das_raias: {nome da raia: [etapas]}, de cima para baixo.
    A chave é lida da variável de ambiente ANTHROPIC_API_KEY.
    """
    if not narracao.strip():
        raise ErroProcesso("A narração está vazia. Descreva o processo e tente de novo.")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise ErroProcesso("Falta a chave: preencha ANTHROPIC_API_KEY no .env (local) ou nos Secrets (deploy).")
    try:
        proc = extrair_processo(narracao)
    except anthropic.AuthenticationError as erro:
        raise ErroProcesso("Chave recusada: confira a ANTHROPIC_API_KEY.") from erro
    except anthropic.RateLimitError as erro:
        raise ErroProcesso("Limite de uso atingido. Espere um pouco e tente de novo.") from erro
    except anthropic.APIStatusError as erro:
        raise ErroProcesso(f"A API devolveu erro {erro.status_code}: {erro.message}") from erro
    except anthropic.APIConnectionError as erro:
        raise ErroProcesso("Sem conexão com a API. Confira a rede ou o proxy.") from erro
    conferir_processo(proc)
    xml = montar_xml(proc)
    return xml, validar_bpmn(xml)


def main():
    load_dotenv(PASTA / ".env", override=True)
    print("Gerando o BPMN a partir da narração...")
    try:
        xml, resumo = gerar_bpmn(NARRACAO)
    except ErroProcesso as erro:
        sys.exit(str(erro))
    SAIDA.write_text(xml, encoding="utf-8")
    for raia, etapas in resumo.items():
        print(f"  [{raia}] " + " | ".join(etapas))
    print(f"OK: {len(resumo)} raia(s), XML validado.\nArquivo: {SAIDA}")


if __name__ == "__main__":
    main()
