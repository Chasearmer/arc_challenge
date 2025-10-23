#!/usr/bin/env python3
import sys
from typing import Optional

import numpy as np
import pandas as pd
import h5py
import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(pretty_exceptions_show_locals=False)
console = Console()


def is_anndata_file(h5_path: str) -> bool:
    """Heuristically detect AnnData/Scanpy-style file."""
    try:
        with h5py.File(h5_path, "r") as f:
            keys = set(f.keys())
            if {"obs", "X"}.issubset(keys):
                return True
            # Some files store an anndata version attribute
            for k in ("anndata_version", "encoding-type", "encoding-version"):
                if k in f.attrs or any(k in (getattr(g, "attrs", {}) or {}) for g in f.values()):
                    return True
    except Exception:
        pass
    return False


def try_read_obs_via_anndata(h5_path: str) -> Optional[pd.DataFrame]:
    """Prefer Anndata's backed mode if available."""
    try:
        import anndata as ad
        adata = ad.read_h5ad(h5_path, backed="r")  # keeps X on disk
        # obs is usually small enough to materialize
        obs = adata.obs.copy()
        # Ensure plain dtypes (avoid pandas extension quirks for quick profiling)
        for c in obs.columns:
            if isinstance(obs[c].dtype, pd.CategoricalDtype):
                obs[c] = obs[c].astype("object")
        return obs
    except Exception:
        return None


def read_obs_via_h5py(h5_path: str) -> Optional[pd.DataFrame]:
    """
    Fallback reader for AnnData-like files without anndata installed.
    Reconstructs obs by reading datasets under group 'obs'.
    """
    with h5py.File(h5_path, "r") as f:
        if "obs" not in f:
            return None
        g = f["obs"]
        cols: dict[str, pd.Series] = {}
        index_col = None

        for name, obj in g.items():
            if not isinstance(obj, h5py.Dataset):
                continue
            arr = obj[()]

            # Handle bytes to str
            if isinstance(arr, (bytes, np.bytes_, np.void)):
                arr = np.array([arr.decode("utf-8", "ignore")], dtype=object)
            elif hasattr(arr, "dtype") and (arr.dtype.kind in ("S", "O")):
                try:
                    arr = np.array(np.char.decode(arr.astype("S"), "utf-8", "ignore"), dtype=object)
                except Exception:
                    # leave as-is (object)
                    arr = arr.astype(object)

            # Flatten 1D only
            if arr.ndim == 1:
                cols[name] = pd.Series(arr)
            elif arr.ndim == 2 and arr.shape[1] == 1:
                cols[name] = pd.Series(arr[:, 0])
            else:
                # Skip multi-d arrays in obs (rare)
                continue

            if name in ("_index", "index"):
                index_col = name

        if not cols:
            return None

        df = pd.DataFrame(cols)
        if index_col in df.columns:
            df = df.set_index(index_col, drop=True)

        return df


def try_read_hdfstore_any_table(h5_path: str, sample_rows: Optional[int] = None) -> Optional[pd.DataFrame]:
    """
    If this is a pandas HDFStore with tabular nodes, try to pull one table (or sample of it).
    """
    try:
        with pd.HDFStore(h5_path, mode="r") as store:
            keys = store.keys()
            # Prefer a key named 'table', 'data', or first key
            preferred = None
            for cand in ("/table", "/data", "/df", "/X"):
                if cand in keys:
                    preferred = cand
                    break
            if preferred is None:
                if len(keys) == 0:
                    return None
                preferred = keys[0]
            if sample_rows:
                return store.select(preferred, stop=sample_rows)
            return store[preferred]
    except Exception:
        return None


def infer_series_role(s: pd.Series, min_numeric_ratio: float = 0.95) -> str:
    """
    Infer role: 'numeric', 'numeric-from-string', 'boolean', or 'categorical'.
    """
    if pd.api.types.is_bool_dtype(s):
        return "boolean"

    if pd.api.types.is_numeric_dtype(s):
        return "numeric"

    # Try parse numeric from strings/objects
    try:
        parsed = pd.to_numeric(s, errors="coerce")
        ratio = parsed.notna().mean()
        if ratio >= min_numeric_ratio:
            return "numeric-from-string"
    except Exception:
        pass

    return "categorical"


def summarize_numeric(s: pd.Series) -> dict:
    s = pd.to_numeric(s, errors="coerce")
    desc = {}
    desc["count"] = int(s.notna().sum())
    if desc["count"] == 0:
        return desc
    q = s.quantile([0.0, 0.05, 0.25, 0.5, 0.75, 0.95, 1.0])
    desc.update({
        "n_nans": int(s.isna().sum()),
        "mean": float(s.mean()),
        "std": float(s.std(ddof=1)) if s.notna().sum() > 1 else float("nan"),
        "min": float(q.loc[0.0]),
        "p05": float(q.loc[0.05]),
        "p25": float(q.loc[0.25]),
        "median": float(q.loc[0.5]),
        "p75": float(q.loc[0.75]),
        "p95": float(q.loc[0.95]),
        "max": float(q.loc[1.0]),
        "n_unique": int(s.nunique(dropna=True)),
    })
    return desc


def analyze_anndata_structure(h5_path: str) -> dict:
    """Analyze the structure of an AnnData file including X matrix and var."""
    try:
        import anndata as ad
        adata = ad.read_h5ad(h5_path, backed="r")
        
        info = {
            "n_obs": adata.n_obs,
            "n_vars": adata.n_vars,
            "obs_shape": (adata.n_obs, len(adata.obs.columns)),
            "obs_columns": list(adata.obs.columns),
            "var_shape": (adata.n_vars, len(adata.var.columns)) if adata.var is not None else (0, 0),
            "var_columns": list(adata.var.columns) if adata.var is not None else [],
            "X_shape": adata.X.shape if adata.X is not None else None,
            "X_type": str(type(adata.X).__name__) if adata.X is not None else None,
        }
        
        # Sample a small portion of X to get statistics
        if adata.X is not None and adata.n_obs > 0 and adata.n_vars > 0:
            sample_size = min(1000, adata.n_obs)
            sample_genes = min(100, adata.n_vars)
            
            # Get a small sample
            x_sample = adata.X[:sample_size, :sample_genes]
            if hasattr(x_sample, "toarray"):
                x_sample = x_sample.toarray()
            
            info["X_sample_stats"] = {
                "mean": float(np.mean(x_sample)),
                "std": float(np.std(x_sample)),
                "min": float(np.min(x_sample)),
                "max": float(np.max(x_sample)),
                "median": float(np.median(x_sample)),
                "n_zeros": int(np.sum(x_sample == 0)),
                "n_total": int(x_sample.size),
                "sparsity": float(np.sum(x_sample == 0) / x_sample.size),
            }
        
        # Get var info if available - always try to get it even if no columns
        if adata.var is not None:
            info["var_df"] = adata.var.copy()
            for c in info["var_df"].columns:
                if isinstance(info["var_df"][c].dtype, pd.CategoricalDtype):
                    info["var_df"][c] = info["var_df"][c].astype("object")
        
        return info
    except Exception as e:
        console.print(f"[yellow]Could not analyze AnnData structure: {e}[/]")
        return {}


@app.command()
def main(
    path: str = "/insomnia001/depts/pmg/users/ea2901/projects/vcc/data/competition_train.h5",
    sample_rows: int | None = None,
):
    """First-level profile of columns inside a large HDF5."""

    df = None
    mode = None
    anndata_info = {}

    # Detect format & load a columnar DataFrame
    with console.status("[bold green]Loading HDF5 file...") as status:
        if is_anndata_file(path):
            # Get full AnnData structure info first
            anndata_info = analyze_anndata_structure(path)
            
            df = try_read_obs_via_anndata(path)
            if df is None:
                df = read_obs_via_h5py(path)
            mode = "AnnData-obs"
        else:
            # Try pandas HDFStore
            df = try_read_hdfstore_any_table(path, sample_rows=sample_rows)
            mode = "HDFStore-table" if df is not None else None

    if df is None:
        console.print("[bold red]Could not extract a columnar table (obs or HDFStore table) from this HDF5.[/]")
        console.print("If this is an AnnData file, install 'anndata' and retry, or provide guidance on the table key.")
        sys.exit(2)

    # If AnnData, show full structure first
    if anndata_info:
        console.print("\n[bold cyan]=== AnnData File Structure ===[/]")
        console.print("\n[bold]Three Main Components:[/]")
        
        # obs (cell metadata)
        obs_shape = anndata_info.get('obs_shape', (0, 0))
        console.print(f"  [cyan]obs[/] (cell metadata):     {obs_shape[0]:>7,} rows × {obs_shape[1]:>3,} columns")
        
        # X (expression matrix)
        x_shape = anndata_info.get('X_shape', (0, 0))
        x_type = anndata_info.get('X_type', 'N/A')
        console.print(f"  [cyan]X[/] (expression matrix):  {x_shape[0]:>7,} rows × {x_shape[1]:>5,} columns  [yellow]({x_type})[/]")
        
        # var (gene metadata)
        var_shape = anndata_info.get('var_shape', (0, 0))
        console.print(f"  [cyan]var[/] (gene metadata):    {var_shape[0]:>7,} rows × {var_shape[1]:>3,} columns")
        
        if "X_sample_stats" in anndata_info:
            console.print("\n[bold cyan]=== Gene Expression Matrix (X) Sample Statistics ===[/]")
            stats = anndata_info["X_sample_stats"]
            console.print(f"Sample size: {stats['n_total']:,} values")
            console.print(f"Mean: {stats['mean']:.4f}")
            console.print(f"Std: {stats['std']:.4f}")
            console.print(f"Median: {stats['median']:.4f}")
            console.print(f"Min: {stats['min']:.4f}")
            console.print(f"Max: {stats['max']:.4f}")
            console.print(f"Sparsity: {stats['sparsity']:.2%} (zeros)")

    # Analyze obs (cell metadata)
    console.print("\n[bold cyan]=== Cell Metadata (obs) Analysis ===[/]")
    analyze_metadata_table(df, "obs", mode)

    # Analyze var (gene metadata) if available
    if anndata_info and "var_df" in anndata_info and anndata_info["var_df"] is not None:
        var_df = anndata_info["var_df"]
        if len(var_df) > 0:
            console.print("\n[bold cyan]=== Gene Metadata (var) Analysis ===[/]")
            analyze_metadata_table(var_df, "var", "AnnData-var")

    console.print("\n[bold green]Done.[/]")


def analyze_metadata_table(df: pd.DataFrame, table_name: str, mode: str):
    """Analyze and display detailed statistics for a metadata table (obs or var)."""
    n_rows, n_cols = df.shape
    console.print(f"Source: [yellow]{mode}[/]")
    console.print(f"Shape: [green]{n_rows:,}[/] rows x [green]{n_cols:,}[/] columns")
    
    # Show index information (especially important for var which may have gene names as index)
    if df.index.name or not all(df.index == range(len(df))):
        console.print(f"Index name: [cyan]{df.index.name or '(unnamed)'}[/]")
        if len(df) > 0:
            console.print(f"Index dtype: [cyan]{df.index.dtype}[/]")
            console.print(f"First 5 index values: [yellow]{list(df.index[:5])}[/]")
            console.print(f"Last 5 index values: [yellow]{list(df.index[-5:])}[/]")
            
            # Special note for var with 0 columns but meaningful index
            if n_cols == 0 and table_name == "var" and len(df) > 0:
                console.print(f"[dim italic]Note: Gene names are stored in the index. No additional metadata columns present.[/]")
    
    try:
        mem_mb = df.memory_usage(deep=True).sum() / (1024**2)
        console.print(f"Approx. DataFrame memory: [blue]{mem_mb:.2f} MB[/]")
    except Exception:
        pass

    # Infer roles per column
    roles = {}
    for c in df.columns:
        try:
            roles[c] = infer_series_role(df[c])
        except Exception:
            roles[c] = "unknown"

    # Print a compact schema summary
    console.print(f"\n[bold cyan]=== {table_name.capitalize()} Column Types ===[/]")
    type_counts = {}
    for c, r in roles.items():
        type_counts[r] = type_counts.get(r, 0) + 1
    
    type_table = Table(title="Column Types")
    type_table.add_column("Type", style="cyan")
    type_table.add_column("Count", justify="right", style="green")
    for k in sorted(type_counts.keys()):
        type_table.add_row(k, str(type_counts[k]))
    console.print(type_table)

    # Detailed per-column summary
    console.print(f"\n[bold cyan]=== {table_name.capitalize()} Column Details ===[/]")
    for c in df.columns:
        r = roles[c]
        s = df[c]
        console.print(f"\n[bold]-- {c} [[{r}]][/]")

        if r in ("numeric", "numeric-from-string"):
            stats = summarize_numeric(s)
            for k in ["count", "n_nans", "n_unique", "mean", "std", "min", "p05", "p25", "median", "p75", "p95", "max"]:
                if k in stats:
                    console.print(f"{k:>8s}: {stats[k]}")

        elif r == "boolean":
            vc = s.value_counts(dropna=False).head(10)
            console.print("value_counts (top 10 incl. NaN):")
            console.print(vc.to_string())

        else:  # categorical or unknown/object-like
            try:
                nunq = s.nunique(dropna=True)
                console.print(f"unique_non_na: {nunq}")
                vc = s.value_counts(dropna=True).head(10)
                console.print("top_values (top 10):")
                console.print(vc.to_string())
                n_missing = int(s.isna().sum())
                console.print(f"n_missing: {n_missing}")
            except Exception as e:
                console.print(f"[yellow](categorical summary failed: {e})[/]")


if __name__ == "__main__":
    app()