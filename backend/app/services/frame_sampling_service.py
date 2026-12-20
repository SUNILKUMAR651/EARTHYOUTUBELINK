from dataclasses import dataclass

from app.config import Settings
from app.schemas.frame_schema import ExtractionModeEnum


@dataclass(frozen=True)
class SamplingStrategy:
    mode: ExtractionModeEnum
    base_sample_fps: float
    burst_sample_fps: float
    burst_window_seconds: float
    burst_cooldown_seconds: float
    motion_max_wait_seconds: float
    sensitivity_multiplier: float
    pre_transition_buffer_seconds: float
    periodic_checkpoint_seconds: float

    @property
    def base_interval_seconds(self) -> float:
        return 1.0 / max(0.2, self.base_sample_fps)

    @property
    def burst_interval_seconds(self) -> float:
        return 1.0 / max(0.5, self.burst_sample_fps)


class FrameSamplingService:
    """Computes adaptive sampling rates and burst inspection parameters."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def build_strategy(
        self,
        mode: ExtractionModeEnum,
        source_fps: float,
        duration_seconds: float,
        custom_sample_fps: float | None = None,
    ) -> SamplingStrategy:
        effective_source_fps = max(1.0, min(120.0, source_fps or 30.0))

        if custom_sample_fps is not None:
            base_fps = min(effective_source_fps, float(custom_sample_fps))
            if duration_seconds > 2400.0:
                base_fps = min(base_fps, 0.25)
            elif duration_seconds > 900.0:
                base_fps = min(base_fps, 0.33)
            elif duration_seconds > 180.0:
                base_fps = min(base_fps, 0.50)
            burst_fps = min(effective_source_fps, max(base_fps * 1.8, base_fps + 2.0))
            burst_window = 0.9
            burst_cooldown = 1.6
            motion_max_wait = self.settings.frame_motion_max_wait_seconds
            sensitivity = 0.85 if mode == ExtractionModeEnum.HIGH_QUALITY else (
                0.7 if mode == ExtractionModeEnum.MAXIMUM_ACCURACY else 1.0
            )
        elif mode == ExtractionModeEnum.MAXIMUM_ACCURACY:
            target = self.settings.frame_max_accuracy_sample_fps
            base_fps = min(effective_source_fps, target)
            burst_fps = effective_source_fps if effective_source_fps <= 15.0 else min(effective_source_fps, 15.0)
            burst_window = 1.2
            burst_cooldown = 0.8
            motion_max_wait = 0.5
            sensitivity = 0.7
        elif mode == ExtractionModeEnum.HIGH_QUALITY:
            target = self.settings.frame_high_quality_sample_fps
            if duration_seconds > 2400.0:
                target = min(target, 0.75)
            elif duration_seconds > 900.0:
                target = min(target, 1.0)
            elif duration_seconds > 180.0:
                target = min(target, 1.5)
            base_fps = min(effective_source_fps, target)
            burst_fps = min(effective_source_fps, max(target * 2.0, 10.0))
            burst_window = 1.0
            burst_cooldown = 1.2
            motion_max_wait = max(1.0, self.settings.frame_motion_max_wait_seconds * 0.65)
            sensitivity = 0.82
        else:
            target = self.settings.frame_balanced_sample_fps
            if duration_seconds > 2400.0:
                target = min(target, 0.35)
            elif duration_seconds > 900.0:
                target = min(target, 0.50)
            elif duration_seconds > 180.0:
                target = min(target, 0.85)
            base_fps = min(effective_source_fps, target)
            burst_fps = min(effective_source_fps, max(target * 2.0, 4.0))
            burst_window = 0.9
            burst_cooldown = 1.6
            motion_max_wait = self.settings.frame_motion_max_wait_seconds
            sensitivity = 1.0

        # Scale periodic checkpoint slightly for very long lectures (>45 min) to avoid excessive idle saves
        checkpoint = self.settings.frame_periodic_checkpoint_seconds
        if duration_seconds > 2700 and mode == ExtractionModeEnum.BALANCED:
            checkpoint = max(checkpoint, 25.0)

        return SamplingStrategy(
            mode=mode,
            base_sample_fps=round(base_fps, 3),
            burst_sample_fps=round(burst_fps, 3),
            burst_window_seconds=burst_window,
            burst_cooldown_seconds=burst_cooldown,
            motion_max_wait_seconds=round(motion_max_wait, 2),
            sensitivity_multiplier=sensitivity,
            pre_transition_buffer_seconds=self.settings.frame_pre_transition_buffer_seconds,
            periodic_checkpoint_seconds=checkpoint,
        )
