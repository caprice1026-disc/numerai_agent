import hashlib
import json
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from contracts.dataset import load_snapshot
from models.baseline import train_predict

root = Path.cwd()
snapshot = root / 'data/metadata/train-row-group-0.parquet'
metadata = root / 'data/metadata/features.json'
expected_metadata = 'ee6c00bc9d5cb78aaab986630138512945301a3c588865ad61da5d0dea5ff634'
expected_snapshot = 'c04e759ef10d37e888fcbcc10ca4ab01b2900062eec5f0c1325c22c651b6fef6'
raw = metadata.read_bytes()
if hashlib.sha256(raw).hexdigest() != expected_metadata:
    raise ValueError('feature metadata hash mismatch')
small = json.loads(raw)['feature_sets']['small']
features = [name for name in pq.read_schema(snapshot).names if name in small]
if set(small) - set(features) != {'feature_country'}:
    raise ValueError('unexpected excluded features')
data = load_snapshot(snapshot, expected_snapshot, features, 'target_jupiter_60', [])
days = sorted(data.date.unique())
training = data[data.date.isin(days[:50])]
validation = data[data.date == days[-1]].drop(columns='target_jupiter_60')
first, model, stats1 = train_predict(training, validation, features, 'target_jupiter_60', 42)
second, model2, stats2 = train_predict(training, validation, features, 'target_jupiter_60', 42)
result = {'purpose': 'data format and reproducibility smoke only; not a historical backtest',
          'snapshot_sha256': expected_snapshot, 'metadata_sha256': expected_metadata,
          'feature_count': len(features), 'excluded_feature': 'feature_country',
          'train_rows': len(training), 'validation_rows': len(validation),
          'train_dates': [str(days[0]), str(days[49])], 'validation_date': str(days[-1]),
          'max_prediction_difference': float(np.max(np.abs(first.prediction - second.prediction))),
          'elapsed_seconds': [stats1['elapsed_seconds'], stats2['elapsed_seconds']],
          'process_peak_memory_bytes': max(stats1['process_peak_memory_bytes'], stats2['process_peak_memory_bytes'])}
print(json.dumps(result, indent=2))
