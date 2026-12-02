"""Helpers for fitting a model to simulated data and checking that it recovers
the values the data were simulated from.

scaffold() puts functions/ on the import path, so notebooks import this with
`import recovery`. The R project's functions/recovery.R does the same. It uses
interval() from bayes.py and the priors from priors.py.

simulate_recovery() works with any model. It takes a function that simulates
an outcome from known values and a function that fits the model, and it fits
each prior set to growing samples of one simulated data set, over as many
simulated data sets as reps asks for:

    parameters = {"alpha": "b_Intercept", "beta": "b_x", "sigma": "sigma"}
    results = recovery.simulate_recovery(
        data,
        simulate=recovery.Simulator("alpha + beta * x", outcome="y"),
        fit=recovery.StanFitter("y", ["Intercept", "x"], parameters),
        truth={"alpha": 0, "beta": 0.33, "sigma": 0.94},
        parameters=parameters,
        prior_sets={"Flat": None, "Stronger": stronger},
        sizes=[10, 100, 1000],
    )
    recovery.recovery_table(results, "beta")
    recovery.plot_recovery(results, "beta")
    recovery.summarize_recovery(results)    # bias, RMSE, and coverage
"""

import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import bayes
import cmdstanpy
import framework as fw
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import priors as priors_module
import seaborn as sns

# Names a Simulator's mu may use as functions
_FUNCTIONS = {
    "exp": np.exp,
    "log": np.log,
    "sqrt": np.sqrt,
    "abs": np.abs,
}


class Simulator:
    """A simulate function for simulate_recovery(): it adds an outcome
    column to data, drawn from mu, an expression in the parameters and data
    columns, at the true values. family: "normal" (needs a sigma),
    "bernoulli" (mu on the log-odds scale), or "poisson" (mu on the log
    scale). A class, not a closure, so worker processes can use it."""

    def __init__(self, mu, outcome="y", family="normal"):
        if family not in ("normal", "bernoulli", "poisson"):
            raise ValueError(
                'family must be "normal", "bernoulli", or "poisson"',
            )
        self.mu = mu
        self.outcome = outcome
        self.family = family

    def __call__(self, data, truth, rng):
        names = {
            **_FUNCTIONS,
            **{col: data[col].to_numpy() for col in data.columns},
            **truth,
        }
        mean = eval(self.mu, {"__builtins__": {}}, names)
        mean = np.broadcast_to(mean, len(data))
        data = data.copy()
        if self.family == "normal":
            data[self.outcome] = rng.normal(mean, truth["sigma"])
        elif self.family == "bernoulli":
            data[self.outcome] = rng.binomial(1, 1 / (1 + np.exp(-mean)))
        else:
            data[self.outcome] = rng.poisson(np.exp(mean))
        return data


# Prior families as stan/regression_priors.stan numbers them
_FLAT, _NORMAL, _STUDENT_T, _EXPONENTIAL = 0, 1, 2, 3


def stan_prior(prior):
    """A Prior from priors.py as the (family, arguments) pair that
    stan/regression_priors.stan takes. None is flat. Half-normal and Half-t
    priors become normal and Student t priors, which Stan folds at sigma's
    lower bound of 0."""
    if prior is None:
        return _FLAT, [0.0, 0.0, 0.0]
    dist = prior.dist
    if isinstance(dist, priors_module._HalfT):
        df = dist.t.args[0]
        return _STUDENT_T, [df, 0.0, dist.t.kwds["scale"]]
    name = dist.dist.name
    if name == "norm":
        return _NORMAL, [dist.mean(), dist.std(), 0.0]
    if name == "halfnorm":
        return _NORMAL, [0.0, dist.kwds["scale"], 0.0]
    if name == "t":
        df = dist.args[0] if dist.args else dist.kwds["df"]
        return _STUDENT_T, [df, dist.mean(), dist.kwds.get("scale", 1.0)]
    if name == "expon":
        return _EXPONENTIAL, [1 / dist.mean(), 0.0, 0.0]
    raise ValueError(f"No Stan prior for {prior.name}")


class StanFitter:
    """A fit function for simulate_recovery(): fits a normal linear
    regression of outcome on terms with stan/regression_priors.stan and
    returns its posterior draws, one column per parameter: b_<term> for each
    coefficient and sigma. "Intercept" as a term is a column of 1s, an
    ordinary coefficient, as with brms's 0 + Intercept.

    A prior is a prior_set() whose names parameters maps to those columns,
    or None for the defaults: flat on every coefficient and default_sigma on
    sigma, Half-t(3, 0, 2.5) as in brms. A prior_set() leaves the parameters
    it does not name at those defaults. The model compiles once. Other
    arguments go to CmdStanModel.sample(), such as chains. A class, not a
    closure, so worker processes can use it."""

    def __init__(
        self,
        outcome,
        terms,
        parameters,
        default_sigma=None,
        model="regression_priors",
        **sample_args,
    ):
        self.outcome = outcome
        self.terms = list(terms)
        self.parameters = dict(parameters)
        self.default_sigma = default_sigma or priors_module.half_t(3, 2.5)
        self.stan_file = str(Path(fw.project_root()) / "stan" / f"{model}.stan")
        self.sample_args = {"chains": 4, "show_progress": False, **sample_args}
        self._model = None
        self.model()  # compile now, before any worker needs the executable

    def __getstate__(self):
        state = self.__dict__.copy()
        state["_model"] = None
        return state

    def model(self):
        if self._model is None:
            self._model = cmdstanpy.CmdStanModel(stan_file=self.stan_file)
        return self._model

    def stan_data(self, data, prior):
        by_column = {}
        if prior is not None:
            by_column = {self.parameters[k]: p for k, p in prior.items()}
        b = [stan_prior(by_column.get(f"b_{term}")) for term in self.terms]
        sigma = stan_prior(by_column.get("sigma", self.default_sigma))
        x = np.column_stack(
            [
                np.ones(len(data))
                if term == "Intercept"
                else data[term].to_numpy(dtype=float)
                for term in self.terms
            ],
        )
        return {
            "N": len(data),
            "K": len(self.terms),
            "X": x,
            "y": data[self.outcome].to_numpy(dtype=float),
            "b_family": [family for family, _ in b],
            "b_args": [args for _, args in b],
            "sigma_family": sigma[0],
            "sigma_args": sigma[1],
        }

    def __call__(self, data, prior, seed):
        with tempfile.TemporaryDirectory() as output_dir:
            fit = self.model().sample(
                data=self.stan_data(data, prior),
                seed=int(seed),
                output_dir=output_dir,
                **self.sample_args,
            )
            b = fit.stan_variable("b")
            draws = pd.DataFrame(
                b,
                columns=[f"b_{term}" for term in self.terms],
            )
            draws["sigma"] = fit.stan_variable("sigma")
        return draws


def _one_fit(draws, set_name, n, truth, parameters):
    rows = []
    for name, column in parameters.items():
        values = draws[column].to_numpy()
        low, high = bayes.interval(values)
        true = truth[name]
        mean = values.mean()
        rows.append(
            {
                "set": set_name,
                "n": n,
                "parameter": name,
                "truth": true,
                "mean": mean,
                "sd": values.std(ddof=1),
                "low": low,
                "high": high,
                "error": mean - true,
                "rmse": np.sqrt(np.mean((values - true) ** 2)),
                "covered": low <= true <= high,
            },
        )
    return rows


def _one_rep(rep, rep_seed, job):
    rng = np.random.default_rng(rep_seed)
    data, units = job["data"], job["units"]
    order = rng.permutation(pd.unique(units))
    simulated = job["simulate"](data, job["truth"], rng)
    sizes, sets = job["sizes"], job["prior_sets"]
    fit_seeds = rng.integers(2**31 - 1, size=len(sets) * len(sizes))
    rows = []
    fits = 0
    for set_name, prior in sets.items():
        for n in sizes:
            if n < job["min_n"].get(set_name, 0):
                continue
            if job["sample_by"] is None:
                sample = simulated.iloc[order[:n]]
            else:
                sample = simulated[np.isin(units, order[:n])]
            draws = job["fit"](sample, prior, fit_seeds[fits])
            fits += 1
            rows += _one_fit(
                draws,
                set_name,
                n,
                job["truth"],
                job["parameters"],
            )
    return [{"rep": rep, **row} for row in rows]


def simulate_recovery(
    data,
    simulate,
    fit,
    truth,
    parameters,
    prior_sets,
    sizes,
    reps=1,
    min_n=None,
    sample_by=None,
    seed=2026,
    cores=1,
    file=None,
):
    """Fit each prior set to the first n rows (or clusters) of a simulated
    data set, for each n in sizes, and compare each parameter's posterior
    with the value the data were simulated from.

    data: real data that supplies the predictors. simulate: function(data,
    truth, rng) that returns data with a simulated outcome, such as
    Simulator(). fit: function(data, prior, seed) that returns posterior
    draws, such as StanFitter(). truth: the true values, named as simulate
    expects. parameters: the draw column for each name in truth. prior_sets:
    a dict of priors that fit accepts; None is the fitter's default. sizes:
    sample sizes, each sample holding the smaller ones. reps: how many
    simulated data sets. min_n: the smallest n to fit for a set, such as
    {"Flat": 3}; smaller sizes are skipped. sample_by: a cluster column, so
    sizes count clusters. seed: one seed for the whole run. cores: reps run
    in parallel processes, so simulate and fit must be picklable. file: a
    .parquet cache; if it exists it is read instead.

    Returns one row per rep, prior set, size, and parameter: truth,
    posterior mean, sd, low and high (95% interval), error (mean minus
    truth), rmse (from the draws, sqrt(error^2 + sd^2) up to rounding), and
    covered."""
    if file is not None and Path(file).exists():
        return pd.read_parquet(file)
    data = data.reset_index(drop=True)
    units = (
        np.arange(len(data))
        if sample_by is None
        else data[sample_by].to_numpy()
    )
    sizes = [n for n in sizes if n <= len(pd.unique(units))]
    rep_seeds = np.random.default_rng(seed).integers(2**31 - 1, size=reps)
    job = {
        "data": data,
        "units": units,
        "simulate": simulate,
        "fit": fit,
        "truth": dict(truth),
        "parameters": dict(parameters),
        "prior_sets": dict(prior_sets),
        "sizes": sizes,
        "min_n": dict(min_n or {}),
        "sample_by": sample_by,
    }
    reps_list = range(1, reps + 1)
    if cores > 1 and reps > 1:
        with ProcessPoolExecutor(max_workers=cores) as pool:
            results = list(
                pool.map(
                    _one_rep,
                    reps_list,
                    rep_seeds,
                    [job] * reps,
                ),
            )
    else:
        results = [_one_rep(r, s, job) for r, s in zip(reps_list, rep_seeds)]
    results = pd.DataFrame([row for rows in results for row in rows])
    results["set"] = pd.Categorical(results["set"], categories=list(prior_sets))
    results["parameter"] = pd.Categorical(
        results["parameter"],
        categories=list(parameters),
    )
    if file is not None:
        Path(file).parent.mkdir(parents=True, exist_ok=True)
        results.to_parquet(file)
    return results


def summarize_recovery(results):
    """Average simulate_recovery() over reps: one row per prior set, size,
    parameter, and true value, so runs with different truths can be
    combined. bias is the mean error and bias_mcse its Monte Carlo standard
    error; rmse is the root mean squared error of the posterior mean;
    posterior_rmse the mean of each fit's rmse; coverage the share of 95%
    intervals that hold the truth; width the mean interval width."""
    grouped = results.assign(
        error_sq=results["error"] ** 2,
        width=results["high"] - results["low"],
    ).groupby(["set", "n", "parameter", "truth"], observed=True, sort=False)
    summary = grouped.agg(
        reps=("error", "size"),
        mean=("mean", "mean"),
        bias=("error", "mean"),
        error_sd=("error", "std"),
        rmse=("error_sq", "mean"),
        posterior_rmse=("rmse", "mean"),
        coverage=("covered", "mean"),
        width=("width", "mean"),
    ).reset_index()
    summary.insert(
        7,
        "bias_mcse",
        summary.pop("error_sd") / np.sqrt(summary["reps"]),
    )
    summary["rmse"] = np.sqrt(summary["rmse"])
    return summary


def recovery_table(results, parameter, value="error", digits=3):
    """One parameter as a table: a row per size, a column per prior set.
    value is a column of simulate_recovery() (for one rep) or
    summarize_recovery(), or a text column made from them."""
    rows = results[results["parameter"] == parameter]
    table = rows.pivot_table(
        index="n",
        columns="set",
        values=value,
        aggfunc="first",
        observed=True,
    ).sort_index()
    if pd.api.types.is_numeric_dtype(rows[value]):
        table = table.round(digits) + 0.0  # + 0.0 turns -0.0 into 0.0
    table = table.astype(object).where(table.notna(), "")
    table.index = [f"{n:,}" for n in table.index]
    table.index.name = "n"
    table.columns.name = None
    return table.reset_index()


def show_table(table, caption=None, digits=3):
    """A recovery_table() for display, with a caption and no row numbers."""
    styler = table.style.hide(axis="index").format(precision=digits)
    if caption:
        styler = styler.set_caption(caption)
    return styler


def plot_recovery(
    results,
    parameter,
    show="estimate",
    y_label=None,
    facet=None,
):
    """One parameter by sample size, log scale, a color per prior set.
    show="estimate": posterior mean and 95% interval of rep 1, with a dashed
    line at the truth. "bias": mean error over reps, with a band of 2 Monte
    Carlo SEs. "rmse": root mean squared error over reps. facet: a column,
    such as "truth", with a panel per value."""
    if show not in ("estimate", "bias", "rmse"):
        raise ValueError('show must be "estimate", "bias", or "rmse"')
    rows = results[results["parameter"] == parameter]
    sizes = np.sort(rows["n"].unique())
    sets = list(rows["set"].cat.categories)
    colors = dict(zip(sets, sns.color_palette("colorblind", len(sets))))
    panels = [None] if facet is None else list(np.sort(rows[facet].unique()))
    fig, axes = plt.subplots(
        1,
        len(panels),
        figsize=(10 if facet else 6, 3.5),
        sharey=True,
        squeeze=False,
    )
    if show != "estimate":
        summary = summarize_recovery(rows)
    for ax, panel in zip(axes.flat, panels):
        if show == "estimate":
            part = rows[rows["rep"] == 1]
            if panel is not None:
                part = part[part[facet] == panel]
            ax.axhline(
                part["truth"].iloc[0],
                linestyle="--",
                color="0.3",
                linewidth=0.8,
            )
            # Dodge each set sideways, by a constant step on the log scale
            steps = np.linspace(-0.06, 0.06, len(sets))
            for step, name in zip(steps, sets):
                one = part[part["set"] == name]
                x = one["n"] * 10**step
                ax.errorbar(
                    x,
                    one["mean"],
                    yerr=[one["mean"] - one["low"], one["high"] - one["mean"]],
                    fmt="o",
                    markersize=4,
                    linewidth=1,
                    color=colors[name],
                    label=name,
                )
        else:
            part = summary
            if panel is not None:
                part = part[part[facet] == panel]
            ax.axhline(0, color="0.3", linewidth=0.8)
            for name in sets:
                one = part[part["set"] == name].sort_values("n")
                if show == "bias":
                    ax.fill_between(
                        one["n"],
                        one["bias"] - 2 * one["bias_mcse"],
                        one["bias"] + 2 * one["bias_mcse"],
                        color=colors[name],
                        alpha=0.15,
                        linewidth=0,
                    )
                ax.plot(
                    one["n"],
                    one[show],
                    marker="o",
                    markersize=4,
                    color=colors[name],
                    label=name,
                )
        ax.set_xscale("log")
        ax.set_xticks(sizes)
        ax.set_xticklabels([f"{n:,}" for n in sizes], fontsize=7)
        ax.minorticks_off()
        ax.set_xlabel("Sample size")
        if panel is not None:
            ax.set_title(f"{facet}: {panel:g}")
    default = {
        "estimate": "Posterior mean and 95% interval",
        "bias": "Bias",
        "rmse": "RMSE",
    }
    axes[0, 0].set_ylabel(y_label or default[show])
    handles, labels = axes[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="center right", frameon=False)
    fig.tight_layout(rect=(0, 0, 0.9, 1))
    plt.show()
