"""Scholar-Inbox-style paper recommendation for paper_reels."""
import os

# Small dense problems (5k x 256 logistic regressions): oversubscribed BLAS threads on many-core
# machines make each fit ~100x slower, so cap the thread pools before numpy is imported.
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, os.environ.get("SR_BLAS_THREADS", "8"))
