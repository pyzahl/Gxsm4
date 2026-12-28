TEX = local-microscope-copilot.tex
PDF = local-microscope-copilot.pdf
LOGO = ../../../icons/gxsm4-icon.svg
BACKGROUNDS = backgrounds/content-background.jpeg backgrounds/dark-background.jpeg
FIGURES = figures/meteorite-molecules.jpg figures/bnl-story-qr.png figures/co-tip-hrafm-crop.png figures/meteorite-molecule-hrafm-crop.png figures/site-scan-map.png \
	figures/hrafm/timeline.png figures/hrafm/overview.png figures/hrafm/mound.png figures/hrafm/looks.png figures/hrafm/pickup.png figures/hrafm/approach.png figures/hrafm/ladder.png figures/hrafm/final-2352.png figures/hrafm/final-2356.png

.PHONY: all clean notes

all: $(PDF)

$(PDF): $(TEX) $(LOGO) $(BACKGROUNDS) $(FIGURES)
	pdflatex --shell-escape -interaction=nonstopmode -halt-on-error $(TEX)
	pdflatex --shell-escape -interaction=nonstopmode -halt-on-error $(TEX)

notes: $(TEX) $(LOGO) $(BACKGROUNDS) $(FIGURES)
	pdflatex --shell-escape -interaction=nonstopmode -halt-on-error -jobname=local-microscope-copilot-notes "\\def\\withnotes{1}\\input{$(TEX)}"
	pdflatex --shell-escape -interaction=nonstopmode -halt-on-error -jobname=local-microscope-copilot-notes "\\def\\withnotes{1}\\input{$(TEX)}"

clean:
	rm -f $(PDF) local-microscope-copilot-notes.* local-microscope-copilot.aux local-microscope-copilot.fdb_latexmk \
		local-microscope-copilot.fls local-microscope-copilot.log \
		local-microscope-copilot.nav local-microscope-copilot.out \
		local-microscope-copilot.snm local-microscope-copilot.synctex.gz \
		local-microscope-copilot.toc local-microscope-copilot.vrb svg-inkscape/gxsm4-icon_svg-raw.pdf
	rmdir svg-inkscape 2>/dev/null || true
