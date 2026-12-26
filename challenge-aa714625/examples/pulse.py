import matplotlib.pyplot as plt
def make_figure():
    plt.style.use("default")
    plt.rcParams.update({"savefig.bbox":"tight", "pdf.fonttype":3, "ps.fonttype":3})
    fig,ax=plt.subplots(figsize=(3,5))
    ax.axvspan(.1,.4, color=(1,0,0,.25),lw=.2)
    ax.axvspan(.5,.8, color=(0,0,1,.50),lw=.2)
    ax.plot([0,1,2],[.2,.5,.1],linewidth=.10,label="Signal",rasterized=True)
    ax.errorbar([1],[.5],yerr=.1,capsize=2,elinewidth=.1)
    ax.grid(True, alpha=.28,linewidth=.1)
    ax.set(xlabel="Time (s)",ylabel="Current (A)",title="Pulse A")
    ax.legend(framealpha=.8)
    return fig
