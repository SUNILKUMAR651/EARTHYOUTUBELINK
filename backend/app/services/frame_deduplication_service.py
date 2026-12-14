import hashlib
from dataclasses import dataclass

from app.config import Settings
from app.services.visual_change_service import PreparedFrameSignature, VisualChangeMetrics, VisualChangeService


@dataclass(frozen=True)
class DuplicateCheckResult:
    is_duplicate: bool
    similarity_score: float
    reason: str


class FrameDeduplicationService:
    """
    Conservative temporal duplicate filter.
    Compares candidate frames only against recent local context frames (not globally across
    the entire lecture) and preserves frames with small localized changes.
    """

    def __init__(self, settings: Settings, visual_change_service: VisualChangeService) -> None:
        self.settings = settings
        self.visual_change_service = visual_change_service

    @staticmethod
    def frame_digest(sig: PreparedFrameSignature) -> str:
        return hashlib.sha256(sig.analysis_gray.tobytes()).hexdigest()

    def check_duplicate(
        self,
        candidate_sig: PreparedFrameSignature,
        recent_anchors: list[tuple[float, str, PreparedFrameSignature]],
        metrics_with_last: VisualChangeMetrics | None,
        conservative_mode: bool = True,
        temporal_window_seconds: float = 45.0,
        candidate_timestamp: float = 0.0,
    ) -> DuplicateCheckResult:
        if not recent_anchors:
            return DuplicateCheckResult(False, 0.0, "First frame in sequence")

        candidate_hash = self.frame_digest(candidate_sig)
        ssim_threshold = self.settings.frame_duplicate_ssim_threshold
        phash_limit = self.settings.frame_duplicate_phash_max_distance
        loc_limit = self.settings.frame_localized_change_threshold * (0.65 if conservative_mode else 1.0)

        if not conservative_mode:
            ssim_threshold = max(0.96, ssim_threshold - 0.015)
            phash_limit += 2

        best_similarity = 0.0
        for anchor_ts, anchor_hash, anchor_sig in reversed(recent_anchors):
            if candidate_timestamp - anchor_ts > temporal_window_seconds:
                continue

            if candidate_hash == anchor_hash:
                return DuplicateCheckResult(
                    is_duplicate=True,
                    similarity_score=1.0,
                    reason="Exact normalized frame match within recent temporal window",
                )

            if metrics_with_last is not None and anchor_sig is recent_anchors[-1][2]:
                ssim = metrics_with_last.ssim_score
                phash_dist = metrics_with_last.phash_distance
                localized = metrics_with_last.localized_change_score
                edge_delta = metrics_with_last.edge_change_score
            else:
                # O(1) pHash pre-filter avoids expensive SSIM/grid comparisons on clearly distinct anchors
                quick_phash = self.visual_change_service.phash_distance(
                    anchor_sig.phash, candidate_sig.phash
                )
                if quick_phash > phash_limit + 5:
                    continue
                compared = self.visual_change_service.compare(
                    anchor_sig,
                    candidate_sig,
                    preserve_intermediate_steps=True,
                )
                ssim = compared.ssim_score
                phash_dist = compared.phash_distance
                localized = compared.localized_change_score
                edge_delta = compared.edge_change_score

            if ssim > best_similarity:
                best_similarity = ssim

            if (
                ssim >= ssim_threshold
                and phash_dist <= phash_limit
                and localized <= loc_limit
                and edge_delta <= 0.009
            ):
                return DuplicateCheckResult(
                    is_duplicate=True,
                    similarity_score=round(ssim, 4),
                    reason=(
                        f"Near-identical frame within {candidate_timestamp - anchor_ts:.1f}s "
                        f"(SSIM={ssim:.4f}, pHash_dist={phash_dist}, localized={localized:.4f})"
                    ),
                )

        return DuplicateCheckResult(
            is_duplicate=False,
            similarity_score=round(best_similarity, 4),
            reason="Distinct visual state preserved",
        )
