"""SAM2 click-to-segment adapter.

Deliberately *not* in ``engine/``. The engine imports no web framework, no
serial, and treats torch as an optional guarded dependency — that independence
is what makes it testable headless. This adapter manages model checkpoints,
downloads them over HTTP, and loads a neural network; it is infrastructure, and
putting it in ``engine/`` would erode the one boundary in this codebase that is
genuinely clean.

Extracted from web/server.py, where it sat as 222 lines in the middle of the
Flask routing module.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from engine import project as project_mod


DEFAULT_MODEL = "sam2.1_hiera_tiny"


class LocalSam2Adapter:
    """Lazy local SAM 2 image predictor adapter.

    The app can boot without SAM installed. Status and predict surface a clean
    unavailable state instead of importing heavyweight dependencies at module
    import time.
    """

    CHECKPOINT_BASE_URL = 'https://dl.fbaipublicfiles.com/segment_anything_2/092824/'
    # model id -> SAM 2 hydra config. Checkpoint file is f'{model}.pt'.
    MODELS = {
        'sam2.1_hiera_tiny':      'configs/sam2.1/sam2.1_hiera_t.yaml',
        'sam2.1_hiera_small':     'configs/sam2.1/sam2.1_hiera_s.yaml',
        'sam2.1_hiera_base_plus': 'configs/sam2.1/sam2.1_hiera_b+.yaml',
        'sam2.1_hiera_large':     'configs/sam2.1/sam2.1_hiera_l.yaml',
    }

    def __init__(self, checkpoint=None, config=None, model=None):
        self._predictor = None
        self._error = None
        self.setup_state = 'idle'
        self.setup_progress = 0.0
        self._setup_lock = threading.Lock()
        self._setup_thread = None
        # `model` is passed in by the caller (the server reads it from its
        # settings); this module does not reach back into server config.
        model = model or os.environ.get('SAM2_MODEL') or DEFAULT_MODEL
        # Explicit checkpoint/config (constructor or env) pin paths and skip the
        # registry — power-user escape hatch kept from the original adapter.
        self._pin_checkpoint = checkpoint or os.environ.get('SAM2_CHECKPOINT')
        self._pin_config = config or os.environ.get('SAM2_CONFIG')
        # SAM2_AUTO_SETUP gates only checkpoint download (a plain file). Packages
        # are never installed at runtime — the setup scripts own that. Disable it
        # in tests/power-user setups to require an explicit checkpoint.
        self.auto_setup = os.environ.get('SAM2_AUTO_SETUP', '1') not in ('0', 'false', 'False')
        self._apply_model(model if model in self.MODELS else DEFAULT_MODEL)

    def _apply_model(self, model):
        self.model = model
        self.config = self._pin_config or self.MODELS[model]
        self.checkpoint = self._pin_checkpoint or str(
            project_mod.WORKSPACE / 'models' / f'{model}.pt')
        self.checkpoint_url = os.environ.get(
            'SAM2_CHECKPOINT_URL', self.CHECKPOINT_BASE_URL + f'{model}.pt')

    def set_model(self, model):
        if model not in self.MODELS:
            raise ValueError(f'Unknown SAM model {model!r}')
        if model == self.model:
            return
        # An explicit UI choice overrides any env/constructor pin.
        self._pin_checkpoint = None
        self._pin_config = None
        self._predictor = None
        self._error = None
        self.setup_state = 'idle'
        self.setup_progress = 0.0
        self._apply_model(model)
        # Start fetching the newly chosen model so the UI can show progress.
        self.prepare_async()

    def _has_module(self, name):
        import importlib.util

        return importlib.util.find_spec(name) is not None

    def _missing(self):
        missing = [
            name for name in ('sam2', 'torch', 'torchvision')
            if not self._has_module(name)
        ]
        if not Path(self.checkpoint).exists():
            missing.append('checkpoint')
        return missing

    @staticmethod
    def _setup_incomplete_error(missing):
        return (
            'PlotterForge setup is incomplete: missing '
            + ', '.join(missing)
            + '. Run setup-windows.bat on Windows or ./setup-macos.command on macOS.'
        )

    def _download_checkpoint(self):
        import urllib.request

        self.setup_state = 'downloading'
        self.setup_progress = 0.0
        target = Path(self.checkpoint)
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_suffix(target.suffix + '.part')

        def hook(blocks, block_size, total):
            if total and total > 0:
                self.setup_progress = min(1.0, blocks * block_size / total)

        urllib.request.urlretrieve(self.checkpoint_url, part, reporthook=hook)
        part.replace(target)
        self.setup_progress = 1.0

    def _ensure_setup(self):
        # Never install packages at runtime — that is the setup scripts' job.
        # Missing modules are a hard, actionable error.
        missing_modules = [
            name for name in ('sam2', 'torch', 'torchvision')
            if not self._has_module(name)
        ]
        if missing_modules:
            raise RuntimeError(self._setup_incomplete_error(missing_modules))
        # Checkpoint is a plain file: download it on demand when auto-setup is on.
        if not Path(self.checkpoint).exists():
            if self.auto_setup:
                self._download_checkpoint()
            else:
                raise RuntimeError(self._setup_incomplete_error(['checkpoint']))
        self.setup_state = 'ready'

    def prepare_async(self):
        """Run install/download in the background so status() can report progress
        without blocking the request. No-op if already ready or in flight."""
        if not self.auto_setup or self._predictor is not None:
            return
        with self._setup_lock:
            if self._setup_thread and self._setup_thread.is_alive():
                return
            if self.setup_state == 'ready' and Path(self.checkpoint).exists():
                return

            def run():
                try:
                    self._ensure_setup()
                except Exception as exc:  # surfaced via status()/setup_state
                    self._error = str(exc)
                    self.setup_state = 'error'

            self._error = None
            self._setup_thread = threading.Thread(target=run, daemon=True)
            self._setup_thread.start()

    @staticmethod
    def _device_for(torch):
        if torch.cuda.is_available():
            return 'cuda'
        mps = getattr(getattr(torch, 'backends', None), 'mps', None)
        if mps is not None and mps.is_available():
            return 'mps'
        return 'cpu'

    def _load(self):
        if self._predictor is not None:
            return self._predictor
        if self._error:
            raise RuntimeError(self._error)
        try:
            self._ensure_setup()
            import numpy as np
            import torch
            from sam2.build_sam import build_sam2
            from sam2.sam2_image_predictor import SAM2ImagePredictor

            if not Path(self.checkpoint).exists():
                raise RuntimeError(
                    f'SAM 2 checkpoint not found at {self.checkpoint}. '
                    'Set SAM2_CHECKPOINT or download sam2.1_hiera_tiny.pt.'
                )
            model = build_sam2(self.config, self.checkpoint, device=self._device_for(torch))
            self._predictor = SAM2ImagePredictor(model)
            self._np = np
            self._torch = torch
            return self._predictor
        except Exception as exc:
            self._error = str(exc)
            raise RuntimeError(self._error) from exc

    def status(self):
        # Purely observational: never install, download, or start background
        # setup. Report the current state; missing pieces are a setup-incomplete
        # error pointing at the platform setup scripts.
        if self._predictor is not None:
            return {'available': True, 'backend': 'sam2', 'model': self.model,
                    'models': list(self.MODELS), 'setup_state': 'ready', 'progress': 1.0}
        missing = self._missing()
        available = not missing and self._error is None
        payload = {
            'available': available,
            'backend': 'sam2',
            'model': self.model,
            'models': list(self.MODELS),
            'checkpoint': self.checkpoint,
            'setup_state': 'ready' if available else self.setup_state,
            'progress': round(self.setup_progress, 3),
            'auto_setup': self.auto_setup,
        }
        if self._error:
            payload['setup_state'] = 'error'
            payload['error'] = self._error
        elif missing:
            payload['setup_state'] = 'error'
            payload['error'] = self._setup_incomplete_error(missing)
        return payload

    def predict(self, image, positive_points, negative_points):
        predictor = self._load()
        np = self._np
        torch = self._torch
        labels = [1] * len(positive_points) + [0] * len(negative_points)
        points = positive_points + negative_points
        if not points:
            raise ValueError('At least one positive point is required')
        point_coords = np.array([[p['x'], p['y']] for p in points], dtype=np.float32)
        point_labels = np.array(labels, dtype=np.int32)
        with torch.inference_mode():
            predictor.set_image(np.array(image.convert('RGB')))
            masks, scores, _ = predictor.predict(
                point_coords=point_coords,
                point_labels=point_labels,
                multimask_output=True,
            )
        index = int(np.argmax(scores)) if len(scores) else 0
        mask = (masks[index].astype(np.uint8) * 255)
        from PIL import Image

        return Image.fromarray(mask, 'L')
