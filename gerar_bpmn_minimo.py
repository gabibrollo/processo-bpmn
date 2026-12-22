"""Gera um processo.bpmn (BPMN 2.0) a partir de uma narração em linguagem natural.

    narração --(Claude, tool use)--> JSON --(este código)--> processo.bpmn

O Claude só entende o texto. Ids, coordenadas e XML são feitos aqui.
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
SAIDA = PASTA / "processo.bpmn"
MODELO = "claude-opus-5-6"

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

_CAMPOS = {
    "nome_processo": TEXTO,
    "eventos": _lista_de(
        {"id": TEXTO, "nome": TEXTO, "tipo": {"type": "string", "enum": ["inicio", "fim"]}}
    ),
    "atividades": _lista_de({"id": TEXTO, "nome": TEXTO, "ator": TEXTO_OU_NULO}),
    "gateways": _lista_de(
        {"id": TEXTO, "nome": TEXTO, "tipo": {"type": "string", "enum": ["exclusivo"]}}
    ),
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

- Use só o que está na narração; não invente etapas.
- Atividades: verbo no infinitivo + objeto, nome curto ("Separar produtos").
- Ator: quem executa a atividade, ou null se a narração não disser.
- Gateways: só decisões "ou" (um único caminho é seguido), com nome em forma de \
pergunta curta. Cada saída leva um rótulo com a condição ("Sim", "Não").
- Rótulo null nos fluxos que não saem de um gateway.
- Exatamente um evento de início e pelo menos um de fim; desfechos diferentes \
são eventos de fim diferentes.
- Os ids são únicos em todo o processo, e "de"/"para" usam esses ids. Todo \
elemento fica conectado do início até algum fim.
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
        raise ValueError(f"O Claude não devolveu o processo (motivo: {resposta.stop_reason}).")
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

    if erros:
        raise ValueError("O processo extraído tem problemas:\n  - " + "\n  - ".join(erros))


# ---------------------------------------------------------------------------
# 3. LAYOUT: em que coluna/linha fica cada figura e por onde passam as setas
# ---------------------------------------------------------------------------
PASSO_X, PASSO_Y = 200, 140  # distância entre centros de colunas / linhas
ORIGEM_X, ORIGEM_Y = 180, 140  # centro da célula (coluna 0, linha 0)
VAO = 80  # espaço livre entre duas colunas de atividades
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


def _calcular_linhas(nos, fluxos, voltas, coluna):
    """Primeiro ramo segue na linha da origem; os demais descem.

    Uma seta que pula colunas ganha células de passagem ("passa", i, c), que
    reservam lugar no meio do caminho. Devolve as linhas e a rota de cada fluxo.
    """
    rotas, pais, filhos = {}, defaultdict(list), defaultdict(list)
    por_coluna = defaultdict(list)
    for no in nos:
        por_coluna[coluna[no]].append(no)
    for i, f in enumerate(fluxos):
        if i in voltas:
            continue
        meio = [("passa", i, c) for c in range(coluna[f["de"]] + 1, coluna[f["para"]])]
        for celula in meio:
            por_coluna[celula[2]].append(celula)
        rotas[i] = [f["de"], *meio, f["para"]]
        for origem, destino in zip(rotas[i], rotas[i][1:]):
            pais[destino].append(origem)
            filhos[origem].append(destino)

    linha = {}
    for c in sorted(por_coluna):

        def preferida(celula):
            opcoes = [(linha[p] + filhos[p].index(celula), linha[p]) for p in pais[celula]]
            return min(opcoes, default=(0, 0))

        livre = 0
        for celula in sorted(por_coluna[c], key=preferida):
            linha[celula] = max(livre, preferida(celula)[0])
            livre = linha[celula] + 1
    return linha, rotas


def calcular_layout(tipos, fluxos):
    """tipos: {id: tag BPMN}. Devolve (caixas, setas).

    caixas: {id: (x, y, largura, altura)}
    setas:  [(pontos, posição do rótulo)], na mesma ordem de fluxos
    """
    nos = list(tipos)
    voltas = _achar_voltas(nos, fluxos)
    coluna = _calcular_colunas(nos, fluxos, voltas)
    linha, rotas = _calcular_linhas(nos, fluxos, voltas, coluna)

    def cx(c):
        return ORIGEM_X + c * PASSO_X

    def cy(l):
        return ORIGEM_Y + l * PASSO_Y

    caixas = {}
    for no, tag in tipos.items():
        larg, alt = TAMANHO[tag]
        caixas[no] = (cx(coluna[no]) - larg // 2, cy(linha[no]) - alt // 2, larg, alt)

    ocupadas = {(coluna[n], linha[n]) for n in nos}
    ocupadas |= {(cel[2], l) for cel, l in linha.items() if isinstance(cel, tuple)}
    ultima_linha = max(linha.values())

    def sai_na_vertical(no, ate):
        """Gateway sai por cima/baixo se não houver nada no caminho até a linha `ate`."""
        l = linha[no]
        faixa = range(l + 1, ate + 1) if ate > l else range(ate, l)
        return tipos[no] == "exclusiveGateway" and all(
            (coluna[no], outra) not in ocupadas for outra in faixa
        )

    # Trechos verticais no mesmo vão entre colunas ganham x diferentes, para
    # não ficarem um em cima do outro. Setas com o mesmo destino se juntam.
    faixas = defaultdict(list)

    def reservar(vao, chave):
        if chave not in faixas[vao]:
            faixas[vao].append(chave)

    def x_no_vao(vao, chave):
        posicao = faixas[vao].index(chave) + 1
        return cx(vao) + (PASSO_X - VAO) // 2 + VAO * posicao // (len(faixas[vao]) + 1)

    def trechos(rota):
        c0 = coluna[rota[0]]
        for k, (a, b) in enumerate(zip(rota, rota[1:])):
            vertical = k == 0 and linha[a] != linha[b] and sai_na_vertical(a, linha[b])
            yield c0 + k, a, b, vertical

    for i, f in enumerate(fluxos):
        if i in voltas:
            if not sai_na_vertical(f["de"], ultima_linha):
                reservar(coluna[f["de"]], ("sai", i))
            reservar(coluna[f["para"]] - 1, ("entra", i))
        else:
            for vao, a, b, vertical in trechos(rotas[i]):
                if linha[a] != linha[b] and not vertical:
                    reservar(vao, b)

    setas = []
    for i, f in enumerate(fluxos):
        x, y, larg, alt = caixas[f["de"]]
        meio_x, meio_y = x + larg // 2, y + alt // 2
        dest_x, dest_y, _, dest_alt = caixas[f["para"]]
        chegada = (dest_x, dest_y + dest_alt // 2)

        if i in voltas:  # desce, passa por baixo de tudo e sobe até o destino
            fundo = cy(ultima_linha) + PASSO_Y // 2 + 20 + 20 * sorted(voltas).index(i)
            entra = x_no_vao(coluna[f["para"]] - 1, ("entra", i))
            if sai_na_vertical(f["de"], ultima_linha):
                pontos = [(meio_x, y + alt), (meio_x, fundo)]
                rotulo = (meio_x + 6, y + alt + 4)
            else:
                sai = x_no_vao(coluna[f["de"]], ("sai", i))
                pontos = [(x + larg, meio_y), (sai, meio_y), (sai, fundo)]
                rotulo = (sai + 6, meio_y + 6)
            pontos += [(entra, fundo), (entra, chegada[1]), chegada]
        else:
            pontos, rotulo = [(x + larg, meio_y)], (x + larg + 6, meio_y - 20)
            for vao, a, b, vertical in trechos(rotas[i]):
                if linha[a] == linha[b]:
                    continue
                y_novo = cy(linha[b])
                if vertical:
                    borda = y + alt if linha[b] > linha[a] else y
                    pontos = [(meio_x, borda), (meio_x, y_novo)]
                    rotulo = (meio_x + 6, y_novo - 20)
                else:
                    gx = x_no_vao(vao, b)
                    if len(pontos) == 1:
                        rotulo = (gx + 6, y_novo - 20)
                    pontos += [(gx, cy(linha[a])), (gx, y_novo)]
            pontos.append(chegada)
        setas.append((pontos, rotulo))
    return caixas, setas


# ---------------------------------------------------------------------------
# 4. JSON -> BPMN 2.0 XML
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


def _rotulo(figura, x, y, largura, altura):
    _sub(_sub(figura, "bpmndi:BPMNLabel"), "dc:Bounds", x=x, y=y, width=largura, height=altura)


def gerar_bpmn(proc):
    """Monta a árvore XML com as duas partes: semântica e desenho."""
    # Ids próprios: os do Claude poderiam ter caracteres proibidos em XML.
    elementos = []  # (id do JSON, tag BPMN, nome, ator)
    eventos = sorted(proc["eventos"], key=lambda e: e["tipo"] != "inicio")
    for e in eventos:
        tag = "startEvent" if e["tipo"] == "inicio" else "endEvent"
        elementos.append((e["id"], tag, e["nome"], None))
    elementos += [(a["id"], "task", a["nome"], a["ator"]) for a in proc["atividades"]]
    elementos += [(g["id"], "exclusiveGateway", g["nome"], None) for g in proc["gateways"]]
    novo_id = {el[0]: f"{el[1]}_{n}" for n, el in enumerate(elementos, 1)}
    fluxos = proc["fluxos"]

    raiz = ET.Element(
        _tag("bpmn:definitions"),
        {"id": "Definitions_1", "targetNamespace": "http://example.org/processo-bpmn"},
    )

    # --- parte semântica: o que acontece e em que ordem ---
    processo = _sub(
        raiz, "bpmn:process", id="Process_1", name=proc["nome_processo"], isExecutable="false"
    )
    for id_json, tag, nome, ator in elementos:
        no = _sub(processo, f"bpmn:{tag}", id=novo_id[id_json], name=nome)
        if ator:
            _sub(no, "bpmn:documentation").text = f"Responsável: {ator}"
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
    caixas, setas = calcular_layout({el[0]: el[1] for el in elementos}, fluxos)
    diagrama = _sub(raiz, "bpmndi:BPMNDiagram", id="BPMNDiagram_1")
    plano = _sub(diagrama, "bpmndi:BPMNPlane", id="BPMNPlane_1", bpmnElement="Process_1")
    for id_json, tag, _, _ in elementos:
        x, y, larg, alt = caixas[id_json]
        no = novo_id[id_json]
        figura = _sub(plano, "bpmndi:BPMNShape", id=f"{no}_di", bpmnElement=no)
        if tag == "exclusiveGateway":
            figura.set("isMarkerVisible", "true")
        _sub(figura, "dc:Bounds", x=x, y=y, width=larg, height=alt)
        if tag == "exclusiveGateway":  # nome acima do losango
            _rotulo(figura, x + larg // 2 - 60, y - 34, 120, 28)
        elif tag != "task":  # nome abaixo do círculo
            _rotulo(figura, x + larg // 2 - 50, y + alt + 6, 100, 28)
    for n, (f, (pontos, (rx, ry))) in enumerate(zip(fluxos, setas), 1):
        ligacao = _sub(plano, "bpmndi:BPMNEdge", id=f"Flow_{n}_di", bpmnElement=f"Flow_{n}")
        for px, py in pontos:
            _sub(ligacao, "di:waypoint", x=px, y=py)
        if f["rotulo"]:
            _rotulo(ligacao, rx, ry, max(24, 7 * len(f["rotulo"])), 14)

    ET.indent(raiz)
    return ET.ElementTree(raiz)


# ---------------------------------------------------------------------------
# 5. VALIDAÇÃO DO ARQUIVO SALVO
# ---------------------------------------------------------------------------


def validar_bpmn(caminho):
    """Relê o arquivo: XML bem formado, referências corretas e tudo com desenho."""
    raiz = ET.parse(caminho).getroot()  # dá ParseError se estiver malformado
    processo = raiz.find("bpmn:process", NS)
    fluxos = {f.get("id"): f for f in processo.findall("bpmn:sequenceFlow", NS)}
    nos = {el.get("id") for el in processo} - set(fluxos)
    figuras = {s.get("bpmnElement") for s in raiz.iterfind(".//bpmndi:BPMNShape", NS)}
    ligacoes = {
        e.get("bpmnElement"): len(e.findall("di:waypoint", NS))
        for e in raiz.iterfind(".//bpmndi:BPMNEdge", NS)
    }
    if any(f.get("sourceRef") not in nos or f.get("targetRef") not in nos for f in fluxos.values()):
        raise ValueError("Há fluxo apontando para um elemento que não existe.")
    if figuras != nos:
        raise ValueError(f"Elementos sem figura correspondente: {figuras ^ nos}")
    if set(ligacoes) != set(fluxos) or min(ligacoes.values()) < 2:
        raise ValueError("Há fluxo sem ligação desenhada.")
    return len(nos), len(fluxos)


# ---------------------------------------------------------------------------


def main():
    load_dotenv(PASTA / ".env", override=True)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("Falta a chave: preencha ANTHROPIC_API_KEY no arquivo .env")

    print("1/3 Claude lendo a narração...")
    try:
        proc = extrair_processo(NARRACAO)
        conferir_processo(proc)
    except anthropic.AuthenticationError:
        sys.exit("Chave recusada: confira ANTHROPIC_API_KEY no .env")
    except anthropic.RateLimitError:
        sys.exit("Limite de uso atingido: espere um pouco e rode de novo.")
    except anthropic.APIStatusError as erro:
        sys.exit(f"A API devolveu erro {erro.status_code}: {erro.message}")
    except anthropic.APIConnectionError as erro:
        sys.exit(f"Sem conexão com a API (rede/proxy?): {erro.__cause__ or erro}")
    except ValueError as erro:
        sys.exit(f"{erro}\nRode de novo ou deixe a narração mais explícita.")

    print("2/3 Gerando o BPMN...")
    gerar_bpmn(proc).write(SAIDA, encoding="UTF-8", xml_declaration=True)

    print("3/3 Validando...")
    nos, fluxos = validar_bpmn(SAIDA)
    print(f"OK: {nos} elementos e {fluxos} fluxos, todos com desenho.\nArquivo: {SAIDA}")


if __name__ == "__main__":
    main()
