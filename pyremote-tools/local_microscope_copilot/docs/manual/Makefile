# Local Microscope Copilot manual: make -> local_microscope_copilot_manual.pdf (LuaLaTeX, IBM Plex fonts from TeX Live)
MAIN = local_microscope_copilot_manual

all: $(MAIN).pdf

$(MAIN).pdf: $(MAIN).tex $(wildcard ch_*.tex)
	latexmk -lualatex -interaction=nonstopmode -halt-on-error $(MAIN).tex

clean:
	latexmk -c $(MAIN).tex

.PHONY: all clean
