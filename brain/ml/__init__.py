"""GoblinMind ML training pipeline (dev machine only, never shipped).

dataset.py joins the brain's local stores into a feature matrix,
features.py names every column, train.py / export.py turn a dataset
into the brain/ml_models.json artifact the watcher loads. numpy and
torch are imported here only, never on the watcher's emit path.
"""
