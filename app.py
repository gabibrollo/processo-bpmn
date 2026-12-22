"""Página Streamlit: cola a narração, vê o diagrama e baixa o .bpmn.

Toda a lógica está em gerar_bpmn_raias.gerar_bpmn; aqui só há tela.
"""

import json
import os

import streamlit as st
from dotenv import load_dotenv
from streamlit.errors import StreamlitSecretNotFoundError

from gerar_bpmn_raias import NARRACAO, PASTA, ErroProcesso, gerar_bpmn

ALTURA_PREVIEW = 520

# bpmn-js em versão fixa. O "integrity" é a impressão digital do arquivo: se o
# CDN entregar algo diferente, o navegador recusa.
PAGINA_PREVIEW = """\
<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<link rel="stylesheet" crossorigin="anonymous"
  href="https://unpkg.com/bpmn-js@18.33.1/dist/assets/diagram-js.css"
  integrity="sha384-AWPGaNcjP5js21rXUd/M+PvbIelMmHlfQIYLIhp5MnZOK4mc4jwjwC6p5PZfoIjW">
<style>
  html, body, #diagrama { height: 100%; margin: 0; background: #fff; }
  #aviso { font: 14px sans-serif; color: #b00020; padding: 12px; }
</style>
</head>
<body>
<div id="aviso" hidden></div>
<div id="diagrama"></div>
<script crossorigin="anonymous"
  src="https://unpkg.com/bpmn-js@18.33.1/dist/bpmn-navigated-viewer.production.min.js"
  integrity="sha384-cQVPsBpUCiEh7PDZuq2g8YhLjgmSV3SB4Ui+OqlKT7LUn7LKtJe0F5AYl5E1ycv2"></script>
<script>
  const xml = __XML__;
  function avisar(texto) {
    const aviso = document.getElementById("aviso");
    aviso.textContent = texto;
    aviso.hidden = false;
  }
  async function desenhar() {
    if (!window.BpmnJS) {
      avisar("Não foi possível carregar o bpmn-js (rede ou proxy?). O download continua valendo.");
      return;
    }
    const visor = new BpmnJS({ container: "#diagrama" });
    try {
      const { warnings } = await visor.importXML(xml);
      visor.get("canvas").zoom("fit-viewport", "auto");
      if (warnings.length) {
        avisar("Avisos do bpmn-js: " + warnings.map((w) => w.message).join(" | "));
      }
    } catch (erro) {
      avisar("O bpmn-js não conseguiu abrir o arquivo: " + erro.message);
    }
  }
  desenhar();
</script>
</body>
</html>
"""


def html_do_preview(xml):
    """Injeta o XML como DADO: um texto JSON sem <, > e &, que nunca vira HTML."""
    dado = json.dumps(xml)  # também cuida de aspas, quebras de linha e acentos
    for caractere in "<>&":
        dado = dado.replace(caractere, f"\\u{ord(caractere):04x}")
    return PAGINA_PREVIEW.replace("__XML__", dado)


def carregar_chave():
    """Usa o .env (local); se não houver chave, tenta o st.secrets (deploy)."""
    load_dotenv(PASTA / ".env", override=True)
    if os.environ.get("ANTHROPIC_API_KEY"):
        return
    try:
        os.environ["ANTHROPIC_API_KEY"] = st.secrets["ANTHROPIC_API_KEY"]
    except (KeyError, StreamlitSecretNotFoundError):
        pass  # gerar_bpmn avisa que falta a chave


def mostrar_resultado(resultado):
    if resultado["narracao"] != st.session_state.narracao:
        st.info("A narração mudou. Este resultado é da versão anterior; gere de novo.")

    st.subheader("Diagrama")
    st.iframe(html_do_preview(resultado["xml"]), height=ALTURA_PREVIEW)
    st.caption("Arraste para mover e use Ctrl + roda do mouse para dar zoom.")
    st.download_button(
        "Baixar .bpmn para o Bizagi",
        data=resultado["xml"].encode("utf-8"),
        file_name="processo.bpmn",
        mime="application/xml",
    )

    st.subheader("Raias e etapas")
    for raia, etapas in resultado["resumo"].items():
        st.text(f"{raia}\n" + "\n".join(f"  • {etapa}" for etapa in etapas))


st.set_page_config(page_title="Narração para BPMN", layout="wide")
st.title("Da narração ao mapa de processo")
st.write(
    "Descreva um processo com suas palavras e receba um mapa BPMN, "
    "com uma raia por responsável, pronto para importar no Bizagi."
)

st.text_area(
    "Narração do processo",
    value=" ".join(NARRACAO.split()),
    height=220,
    key="narracao",
    help="Diga as etapas em ordem, quem faz cada uma e o que acontece em cada decisão.",
)
st.caption("Dica: dite a narração no celular e cole o texto aqui.")

if st.button("Gerar processo", type="primary"):
    st.session_state.pop("resultado", None)  # um erro não deve deixar o mapa antigo na tela
    carregar_chave()
    try:
        with st.spinner("Lendo a narração e montando o diagrama..."):
            xml, resumo = gerar_bpmn(st.session_state.narracao)
    except ErroProcesso as erro:
        st.error(str(erro))
    else:
        st.session_state.resultado = {
            "xml": xml,
            "resumo": resumo,
            "narracao": st.session_state.narracao,
        }

if "resultado" in st.session_state:
    mostrar_resultado(st.session_state.resultado)
