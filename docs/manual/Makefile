# GXSM4 manual: make -> gxsm4_manual.pdf (LuaLaTeX, IBM Plex fonts from TeX Live)
# Same style as the copilot manual (pyremote-tools/local_microscope_copilot/docs/manual).
#   make             extract the plug-in docs, then build the PDF
#   make plugins     extract the plug-in docs from ../../plug-ins into generated/
#   make check-docs  staleness report of the plug-in docs (generated/plugin_docs_report.md)
#   make clean       remove LaTeX build files and generated/
MAIN = gxsm4_manual
PLUGIN_SRC = $(shell find ../../plug-ins -name '*.cpp' -o -name '*.c' -o -name '*.C')

all: $(MAIN).pdf

generated/plugins.tex: tools/plugin_docs.py $(PLUGIN_SRC)
	python3 tools/plugin_docs.py extract

plugins: generated/plugins.tex

check-docs:
	python3 tools/plugin_docs.py check

$(MAIN).pdf: $(MAIN).tex plugin_macros.tex $(wildcard ch_*.tex) generated/plugins.tex
	latexmk -lualatex -interaction=nonstopmode -halt-on-error $(MAIN).tex

clean:
	latexmk -c $(MAIN).tex
	rm -rf generated

.PHONY: all plugins check-docs clean
