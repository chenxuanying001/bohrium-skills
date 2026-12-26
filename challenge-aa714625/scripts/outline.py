# Matplotlib publication export. Keep the source Text objects for layout and measurement.
def outline_figure(fig, spec):
    """Route this figure's PDF/EPS text to native filled glyph paths at draw time.

    Matplotlib lays out and rotates each line, including ticks generated during
    savefig. Its TextToPath adapter also handles mathtext, glyph fallback and
    formula rules. The vector renderer does the actual clipping and painting.
    Raster data and the interactive canvas retain their normal draw methods.
    """
    from functools import wraps
    from types import MethodType
    from matplotlib.backend_bases import RendererBase

    enabled = spec.target_format in ("PDF", "EPS") and spec.raw.get("fonts") == "outline"
    previous = vars(fig).get("_artwork_outline_draw")
    if previous is not None:
        if enabled:
            return fig
        had_draw, saved_draw = vars(fig).pop("_artwork_outline_draw")
        if had_draw:
            fig.draw = saved_draw
        else:
            vars(fig).pop("draw", None)
        return fig
    if not enabled:
        return fig

    original = fig.draw

    @wraps(original)
    def draw_outlined(renderer, *args, **kwargs):
        # A mixed-mode backend switches to Agg only while rendering bitmap
        # layers. Patch its vector instance alone, never the renderer class.
        vector = getattr(renderer, "_vector_renderer", renderer)
        if not any(base.__name__ in {"RendererPdf", "RendererPS"} for base in type(vector).__mro__):
            return original(renderer, *args, **kwargs)
        saved = {k: vars(vector)[k] for k in ("draw_text", "draw_tex") if k in vars(vector)}
        try:
            vector.draw_text = MethodType(RendererBase.draw_text, vector)
            vector.draw_tex = MethodType(RendererBase.draw_tex, vector)
            return original(renderer, *args, **kwargs)
        finally:
            for key in ("draw_text", "draw_tex"):
                if key in saved:
                    setattr(vector, key, saved[key])
                else:
                    vars(vector).pop(key, None)

    fig._artwork_outline_draw = ("draw" in vars(fig), original)
    fig.draw = draw_outlined
    return fig
