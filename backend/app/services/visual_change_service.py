from dataclasses import dataclass

import cv2
import numpy as np

from app.config import Settings
from app.schemas.frame_schema import CandidateEventTypeEnum


@dataclass(frozen=True)
class PreparedFrameSignature:
    """Compact normalized representation used for fast incremental visual comparison."""

    analysis_gray: np.ndarray
    normalized_gray: np.ndarray
    edges: np.ndarray
    edge_density: float
    phash: int
    histogram: np.ndarray


@dataclass(frozen=True)
class VisualChangeMetrics:
    global_diff_score: float
    localized_change_score: float
    edge_change_score: float
    erasure_drop_score: float
    histogram_distance: float
    ssim_score: float
    phash_distance: int
    combined_change_score: float
    is_meaningful_change: bool
    candidate_event_type: CandidateEventTypeEnum
    selection_reason: str


class VisualChangeService:
    """
    Multi-signal visual change detector combining global pixel differences,
    SSIM, perceptual hashing, edge deltas, histograms, and localized grid cells
    to capture small mathematical symbols and possible board erasures.
    """

    ANALYSIS_WIDTH = 480
    GRID_COLS = 8
    GRID_ROWS = 6

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def build_signature(self, bgr_frame: np.ndarray) -> PreparedFrameSignature:
        gray = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY)
        h, w = gray.shape[:2]
        if w != self.ANALYSIS_WIDTH:
            scale = self.ANALYSIS_WIDTH / float(w)
            target_h = max(48, int(round(h * scale)))
            resized = cv2.resize(gray, (self.ANALYSIS_WIDTH, target_h), interpolation=cv2.INTER_AREA)
        else:
            resized = gray

        denoised = cv2.GaussianBlur(resized, (3, 3), 0)

        # Mean-center and scale luminance slightly to tolerate minor global lighting flicker
        mean_val = float(np.mean(denoised))
        std_val = max(12.0, float(np.std(denoised)))
        norm = np.clip(((denoised.astype(np.float32) - mean_val) / std_val) * 42.0 + 128.0, 0, 255).astype(
            np.uint8
        )

        edges = cv2.Canny(denoised, 50, 140)
        edge_density = float(np.count_nonzero(edges)) / float(edges.size)

        phash = self._compute_phash(denoised)

        hist = cv2.calcHist([denoised], [0], None, [32], [0, 256])
        cv2.normalize(hist, hist, alpha=1.0, beta=0.0, norm_type=cv2.NORM_L1)

        return PreparedFrameSignature(
            analysis_gray=denoised,
            normalized_gray=norm,
            edges=edges,
            edge_density=edge_density,
            phash=phash,
            histogram=hist,
        )

    @staticmethod
    def _compute_phash(gray: np.ndarray) -> int:
        small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
        dct = cv2.dct(small)
        low_freq = dct[:8, :8]
        # Exclude DC component at [0, 0] for illumination invariance
        flat = low_freq.flatten()[1:]
        median_val = float(np.median(flat))
        bits = 0
        for idx, val in enumerate(low_freq.flatten()):
            if val > median_val:
                bits |= 1 << idx
        return bits

    @staticmethod
    def phash_distance(hash_a: int, hash_b: int) -> int:
        return (hash_a ^ hash_b).bit_count()

    @staticmethod
    def quick_step_motion_ratio(
        prev_sig: PreparedFrameSignature, curr_sig: PreparedFrameSignature
    ) -> float:
        """Fast O(1) consecutive pixel-motion ratio used to detect active teacher/hand movement."""
        a = prev_sig.analysis_gray
        b = curr_sig.analysis_gray
        if a.shape != b.shape:
            b = cv2.resize(b, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA)
        diff = cv2.absdiff(a, b)
        return float(np.count_nonzero(diff > 22)) / float(diff.size)

    @staticmethod
    def compute_ssim(gray_a: np.ndarray, gray_b: np.ndarray) -> float:
        if gray_a.shape != gray_b.shape:
            gray_b = cv2.resize(gray_b, (gray_a.shape[1], gray_a.shape[0]), interpolation=cv2.INTER_AREA)

        if gray_a.shape[1] > 240:
            scale = 240.0 / float(gray_a.shape[1])
            target_size = (240, max(32, int(round(gray_a.shape[0] * scale))))
            gray_a = cv2.resize(gray_a, target_size, interpolation=cv2.INTER_AREA)
            gray_b = cv2.resize(gray_b, target_size, interpolation=cv2.INTER_AREA)

        img1 = gray_a.astype(np.float32)
        img2 = gray_b.astype(np.float32)

        c1 = np.float32((0.01 * 255) ** 2)
        c2 = np.float32((0.03 * 255) ** 2)

        mu1 = cv2.GaussianBlur(img1, (11, 11), 1.5)
        mu2 = cv2.GaussianBlur(img2, (11, 11), 1.5)

        mu1_sq = mu1 * mu1
        mu2_sq = mu2 * mu2
        mu1_mu2 = mu1 * mu2

        sigma1_sq = cv2.GaussianBlur(img1 * img1, (11, 11), 1.5) - mu1_sq
        sigma2_sq = cv2.GaussianBlur(img2 * img2, (11, 11), 1.5) - mu2_sq
        sigma12 = cv2.GaussianBlur(img1 * img2, (11, 11), 1.5) - mu1_mu2

        numerator = (2.0 * mu1_mu2 + c1) * (2.0 * sigma12 + c2)
        denominator = (mu1_sq + mu2_sq + c1) * (sigma1_sq + sigma2_sq + c2)

        ssim_map = numerator / np.maximum(denominator, np.float32(1e-8))
        score = float(np.mean(ssim_map))
        return round(max(0.0, min(1.0, score)), 4)

    def _compute_localized_and_erasure_scores(
        self, prev_sig: PreparedFrameSignature, curr_sig: PreparedFrameSignature
    ) -> tuple[float, float, float, float]:
        prev_norm = prev_sig.normalized_gray
        curr_norm = curr_sig.normalized_gray
        if prev_norm.shape != curr_norm.shape:
            curr_norm = cv2.resize(
                curr_norm, (prev_norm.shape[1], prev_norm.shape[0]), interpolation=cv2.INTER_AREA
            )
            curr_edges = cv2.resize(
                curr_sig.edges,
                (prev_sig.edges.shape[1], prev_sig.edges.shape[0]),
                interpolation=cv2.INTER_NEAREST,
            )
        else:
            curr_edges = curr_sig.edges

        abs_diff = cv2.absdiff(prev_norm, curr_norm)
        # Threshold minor pixel jitter (<24 intensity) and remove isolated 1-2px noise
        _, raw_mask = cv2.threshold(abs_diff, 24, 255, cv2.THRESH_BINARY)
        significant_mask = cv2.morphologyEx(
            raw_mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8)
        )
        global_diff = float(np.count_nonzero(significant_mask)) / float(significant_mask.size)

        h, w = significant_mask.shape[:2]
        cell_h = max(1, h // self.GRID_ROWS)
        cell_w = max(1, w // self.GRID_COLS)

        max_cell_change = 0.0
        erased_cells = 0
        active_prev_cells = 0

        for r in range(self.GRID_ROWS):
            y0 = r * cell_h
            y1 = h if r == self.GRID_ROWS - 1 else (r + 1) * cell_h
            for c in range(self.GRID_COLS):
                x0 = c * cell_w
                x1 = w if c == self.GRID_COLS - 1 else (c + 1) * cell_w

                cell_mask = significant_mask[y0:y1, x0:x1]
                cell_diff_ratio = float(np.count_nonzero(cell_mask)) / float(cell_mask.size)

                prev_cell_edges = float(np.count_nonzero(prev_sig.edges[y0:y1, x0:x1])) / float(
                    cell_mask.size
                )
                curr_cell_edges = float(np.count_nonzero(curr_edges[y0:y1, x0:x1])) / float(
                    cell_mask.size
                )
                edge_delta = abs(curr_cell_edges - prev_cell_edges)

                cell_score = 0.65 * cell_diff_ratio + 0.35 * min(1.0, edge_delta * 3.0)
                if cell_score > max_cell_change:
                    max_cell_change = cell_score

                if prev_cell_edges > 0.02:
                    active_prev_cells += 1
                    if curr_cell_edges < prev_cell_edges * 0.45 and cell_diff_ratio > 0.02:
                        erased_cells += 1

        # Edge difference across dilated edge maps to tolerate 1-2px camera vibration
        kernel = np.ones((3, 3), np.uint8)
        prev_dil = cv2.dilate(prev_sig.edges, kernel, iterations=1)
        curr_dil = cv2.dilate(curr_edges, kernel, iterations=1)
        new_edges = cv2.bitwise_and(curr_edges, cv2.bitwise_not(prev_dil))
        removed_edges = cv2.bitwise_and(prev_sig.edges, cv2.bitwise_not(curr_dil))
        edge_change_score = float(np.count_nonzero(new_edges) + np.count_nonzero(removed_edges)) / float(
            curr_edges.size
        )

        erasure_drop_score = (
            float(erased_cells) / float(active_prev_cells) if active_prev_cells >= 2 else 0.0
        )

        return (
            round(global_diff, 4),
            round(max_cell_change, 4),
            round(edge_change_score, 4),
            round(erasure_drop_score, 4),
        )

    def compare(
        self,
        prev_sig: PreparedFrameSignature,
        curr_sig: PreparedFrameSignature,
        sensitivity_multiplier: float = 1.0,
        preserve_intermediate_steps: bool = True,
    ) -> VisualChangeMetrics:
        (
            global_diff,
            localized_change,
            edge_change,
            erasure_drop,
        ) = self._compute_localized_and_erasure_scores(prev_sig, curr_sig)

        ssim_score = self.compute_ssim(prev_sig.analysis_gray, curr_sig.analysis_gray)
        phash_dist = self.phash_distance(prev_sig.phash, curr_sig.phash)
        hist_dist = round(
            float(cv2.compareHist(prev_sig.histogram, curr_sig.histogram, cv2.HISTCMP_BHATTACHARYYA)),
            4,
        )

        combined_score = round(
            min(
                1.0,
                max(
                    global_diff,
                    0.55 * (1.0 - ssim_score) + 0.45 * localized_change,
                    edge_change * 2.2,
                ),
            ),
            4,
        )

        vis_thresh = self.settings.frame_visual_change_threshold * sensitivity_multiplier
        loc_thresh = self.settings.frame_localized_change_threshold * sensitivity_multiplier
        scene_thresh = self.settings.frame_scene_transition_threshold
        erasure_thresh = self.settings.frame_erasure_drop_threshold

        # Priority classification of visual-change candidates
        if hist_dist >= scene_thresh or (global_diff >= scene_thresh and ssim_score < 0.72):
            return VisualChangeMetrics(
                global_diff_score=global_diff,
                localized_change_score=localized_change,
                edge_change_score=edge_change,
                erasure_drop_score=erasure_drop,
                histogram_distance=hist_dist,
                ssim_score=ssim_score,
                phash_distance=phash_dist,
                combined_change_score=combined_score,
                is_meaningful_change=True,
                candidate_event_type=CandidateEventTypeEnum.SCENE_TRANSITION,
                selection_reason=(
                    f"Visual transition candidate (SSIM={ssim_score:.3f}, "
                    f"hist_dist={hist_dist:.3f}, global_diff={global_diff:.3f})"
                ),
            )

        if erasure_drop >= erasure_thresh and (prev_sig.edge_density > curr_sig.edge_density * 1.15):
            return VisualChangeMetrics(
                global_diff_score=global_diff,
                localized_change_score=localized_change,
                edge_change_score=edge_change,
                erasure_drop_score=erasure_drop,
                histogram_distance=hist_dist,
                ssim_score=ssim_score,
                phash_distance=phash_dist,
                combined_change_score=combined_score,
                is_meaningful_change=True,
                candidate_event_type=CandidateEventTypeEnum.POSSIBLE_ERASURE,
                selection_reason=(
                    f"Possible board erasure candidate (edge_drop_ratio={erasure_drop:.2f}, "
                    f"localized_diff={localized_change:.3f})"
                ),
            )

        if preserve_intermediate_steps and (
            localized_change >= loc_thresh
            or edge_change >= (0.018 * sensitivity_multiplier)
        ):
            return VisualChangeMetrics(
                global_diff_score=global_diff,
                localized_change_score=localized_change,
                edge_change_score=edge_change,
                erasure_drop_score=erasure_drop,
                histogram_distance=hist_dist,
                ssim_score=ssim_score,
                phash_distance=phash_dist,
                combined_change_score=combined_score,
                is_meaningful_change=True,
                candidate_event_type=CandidateEventTypeEnum.LOCALIZED_CHANGE,
                selection_reason=(
                    f"Localized visual addition/update candidate "
                    f"(cell_diff={localized_change:.3f}, edge_delta={edge_change:.4f}, SSIM={ssim_score:.3f})"
                ),
            )

        if global_diff >= vis_thresh or (1.0 - ssim_score) >= vis_thresh or phash_dist >= 8:
            return VisualChangeMetrics(
                global_diff_score=global_diff,
                localized_change_score=localized_change,
                edge_change_score=edge_change,
                erasure_drop_score=erasure_drop,
                histogram_distance=hist_dist,
                ssim_score=ssim_score,
                phash_distance=phash_dist,
                combined_change_score=combined_score,
                is_meaningful_change=True,
                candidate_event_type=CandidateEventTypeEnum.VISUAL_CHANGE,
                selection_reason=(
                    f"Visual change candidate (global_diff={global_diff:.3f}, "
                    f"SSIM={ssim_score:.3f}, pHash_dist={phash_dist})"
                ),
            )

        return VisualChangeMetrics(
            global_diff_score=global_diff,
            localized_change_score=localized_change,
            edge_change_score=edge_change,
            erasure_drop_score=erasure_drop,
            histogram_distance=hist_dist,
            ssim_score=ssim_score,
            phash_distance=phash_dist,
            combined_change_score=combined_score,
            is_meaningful_change=False,
            candidate_event_type=CandidateEventTypeEnum.PERIODIC_CHECKPOINT,
            selection_reason="No significant visual change detected",
        )
