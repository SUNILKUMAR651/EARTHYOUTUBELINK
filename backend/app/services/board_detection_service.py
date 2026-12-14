from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from app.schemas.ocr_schema import (
    BoardDetectionMetadata,
    BoardRegionSchema,
    BoardSurfaceTypeEnum,
    ExcludedRegionSchema,
)


@dataclass(frozen=True)
class BoardDetectionOutcome:
    cropped_bgr: np.ndarray
    cleaned_bgr: np.ndarray
    metadata: BoardDetectionMetadata
    occlusion_mask: np.ndarray | None = None
    mask_preview_bgr: np.ndarray | None = None
    excluded_regions: list[ExcludedRegionSchema] = field(default_factory=list)


def _order_quad_points(pts: np.ndarray) -> np.ndarray:
    rect = np.zeros((4, 2), dtype="float32")
    s = pts.sum(axis=1)
    rect[0] = pts[np.argmin(s)]  # top-left
    rect[2] = pts[np.argmax(s)]  # bottom-right
    diff = np.diff(pts, axis=1)
    rect[1] = pts[np.argmin(diff)]  # top-right
    rect[3] = pts[np.argmax(diff)]  # bottom-left
    return rect


class BoardDetectionService:
    """
    Phase 5.1 intelligent board-only detector supporting whiteboards, blackboards,
    smartboards, projector slides, promotional banner / toolbar exclusion,
    non-destructive teacher/UI occlusion masking, and reusable video-level overrides.
    """

    ANALYSIS_WIDTH = 640

    @classmethod
    def analyze_video_static_overlays(
        cls,
        frame_paths: list[Path],
    ) -> tuple[BoardRegionSchema | None, list[ExcludedRegionSchema]]:
        """
        Inspect evenly spaced frames across a video to detect static non-educational
        top promotional headers and bottom smartboard/player toolbars.
        Never crops rows that exhibit active writing changes across distant frames.
        """
        valid_frames: list[np.ndarray] = []
        step = max(1, len(frame_paths) // 8)
        for p in frame_paths[::step][:8]:
            if not p.exists():
                continue
            img = cv2.imread(str(p), cv2.IMREAD_COLOR)
            if img is not None and img.size > 0:
                valid_frames.append(img)

        if len(valid_frames) < 2:
            if valid_frames:
                return cls._detect_single_frame_board_window(valid_frames[0])
            return None, []

        h, w = valid_frames[0].shape[:2]
        resized = [
            f if f.shape[:2] == (h, w) else cv2.resize(f, (w, h), interpolation=cv2.INTER_AREA)
            for f in valid_frames
        ]

        # Measure per-row temporal background (20th percentile removes transient moving foreground shirt!)
        hsv_stack_s = np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2HSV)[:, :, 1] for f in resized], axis=0)
        gray_stack = np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in resized], axis=0)
        bg_gray = np.percentile(gray_stack, 20, axis=0)
        bg_sat = np.percentile(hsv_stack_s, 20, axis=0)

        row_temporal_std = np.mean(np.std(gray_stack.astype(np.int16), axis=0), axis=1)
        row_sat = np.mean(bg_sat, axis=1)
        row_luma = np.mean(bg_gray, axis=1)

        # Also measure outer left/right 22% dock strip luma cleanly (free of center teacher standing spot)
        edge_w = max(12, int(w * 0.22))
        dock_luma = np.mean(
            np.concatenate([bg_gray[:, :edge_w], bg_gray[:, w - edge_w :]], axis=1),
            axis=1,
        )
        dock_interior_luma = float(np.median(dock_luma[int(h * 0.25) : int(h * 0.80)]))

        exclusions: list[ExcludedRegionSchema] = []
        top_cut = 0
        bot_cut = h
        left_cut = 0
        right_cut = w

        # Detect top promotional banner by finding the exact boundary where top overlay ends & board canvas begins
        top_search_end = int(h * 0.18)
        interior_luma = float(np.median(row_luma[int(h * 0.25) : int(h * 0.75)]))
        interior_sat = float(np.median(row_sat[int(h * 0.25) : int(h * 0.75)]))

        if top_search_end > 12:
            for y in range(int(h * 0.03), top_search_end):
                run_end = min(h, y + 6)
                band_matches_board = (
                    float(np.mean(np.abs(row_luma[y:run_end] - interior_luma))) < 22.0
                    and float(np.mean(np.abs(row_sat[y:run_end] - interior_sat))) < 22.0
                )
                if not band_matches_board:
                    continue
                above_sat = float(np.mean(row_sat[:y]))
                above_luma = float(np.mean(row_luma[:y]))
                is_static_banner = float(np.mean(row_temporal_std[:y])) < 14.0
                if is_static_banner and (
                    (above_sat - interior_sat >= 28.0 and above_sat >= 42.0)
                    or (abs(above_luma - interior_luma) >= 42.0 and above_sat >= 30.0)
                ):
                    # Step 3px cleanly inside dark canvas past green border pixel
                    top_cut = min(top_search_end, y + 3)
                    break

            if top_cut >= int(h * 0.03):
                exclusions.append(
                    ExcludedRegionSchema(
                        label="promotional_banner_top",
                        reason="Static high-chroma/non-board promotional header detected across lecture frames.",
                        norm_x=0.0,
                        norm_y=0.0,
                        norm_width=1.0,
                        norm_height=round(top_cut / h, 4),
                    )
                )

        # Detect bottom smartboard toolbar / control strip using outer corner dock profile vs dock interior
        for y in range(int(h * 0.985), int(h * 0.86), -1):
            run_start = max(0, y - 6)
            band_matches_dock = (
                float(np.mean(np.abs(dock_luma[run_start:y] - dock_interior_luma))) < 22.0
                and float(np.mean(np.abs(row_sat[run_start:y] - interior_sat))) < 24.0
            )
            if not band_matches_dock:
                continue
            strip_sat = float(np.mean(row_sat[y:]))
            strip_luma = float(np.mean(dock_luma[y:]))
            is_static_dock = float(np.mean(row_temporal_std[y:])) < 26.0
            if is_static_dock and (
                (dock_interior_luma < 120.0 and strip_luma - dock_interior_luma >= 28.0)
                or (strip_sat - interior_sat >= 24.0 and abs(strip_luma - dock_interior_luma) >= 22.0)
            ):
                bot_cut = max(int(h * 0.86), y - 2)
                break
        if bot_cut < h - int(h * 0.02):
            exclusions.append(
                ExcludedRegionSchema(
                    label="toolbar_bottom",
                    reason="Static smartboard/player bottom control strip excluded.",
                    norm_x=0.0,
                    norm_y=round(bot_cut / h, 4),
                    norm_width=1.0,
                    norm_height=round((h - bot_cut) / h, 4),
                )
            )

        # Trim slim static high-chroma vertical neon bezel (< 2.5% left/right) if clearly non-text border
        col_sat = np.mean(bg_sat[top_cut:bot_cut, :], axis=0)
        for x in range(min(int(w * 0.025), 24)):
            if float(col_sat[x]) - interior_sat >= 38.0:
                left_cut = x + 3
        for x in range(w - 1, max(int(w * 0.975), w - 24), -1):
            if float(col_sat[x]) - interior_sat >= 38.0:
                right_cut = x - 3
        if top_cut == 0 and bot_cut == h and not exclusions:
            return cls._detect_single_frame_board_window(valid_frames[0])

        cw = max(16, right_cut - left_cut)
        ch = max(16, bot_cut - top_cut)
        region = BoardRegionSchema(
            x=left_cut,
            y=top_cut,
            width=cw,
            height=ch,
            norm_x=round(left_cut / w, 4),
            norm_y=round(top_cut / h, 4),
            norm_width=round(cw / w, 4),
            norm_height=round(ch / h, 4),
            polygon_points=[
                [left_cut, top_cut],
                [right_cut, top_cut],
                [right_cut, bot_cut],
                [left_cut, bot_cut],
            ],
        )
        return region, exclusions

    @classmethod
    def _detect_single_frame_board_window(
        cls,
        frame_bgr: np.ndarray,
    ) -> tuple[BoardRegionSchema | None, list[ExcludedRegionSchema]]:
        h, w = frame_bgr.shape[:2]
        hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        row_sat = np.mean(hsv[:, :, 1], axis=1)
        row_luma = np.mean(gray, axis=1)
        interior_luma = float(np.mean(gray[int(h * 0.25) : int(h * 0.75), :]))
        interior_sat = float(np.mean(hsv[int(h * 0.25) : int(h * 0.75), :, 1]))

        exclusions: list[ExcludedRegionSchema] = []
        top_cut = 0
        bot_cut = h

        for y in range(int(h * 0.03), int(h * 0.15)):
            run_end = min(h, y + 6)
            if (
                float(np.mean(np.abs(row_luma[y:run_end] - interior_luma))) < 22.0
                and float(np.mean(np.abs(row_sat[y:run_end] - interior_sat))) < 22.0
            ):
                above_sat = float(np.mean(row_sat[:y]))
                above_luma = float(np.mean(row_luma[:y]))
                if (above_sat - interior_sat >= 35.0 and above_sat >= 55.0) or (
                    interior_luma < 90.0 and above_luma - interior_luma >= 55.0 and above_sat >= 35.0
                ):
                    top_cut = y
                    break
        if top_cut >= int(h * 0.03):
            exclusions.append(
                ExcludedRegionSchema(
                    label="promotional_banner_top",
                    reason="High-saturation promotional header band above board canvas excluded.",
                    norm_x=0.0,
                    norm_y=0.0,
                    norm_width=1.0,
                    norm_height=round(top_cut / h, 4),
                )
            )

        for y in range(int(h * 0.97), int(h * 0.87), -1):
            run_start = max(0, y - 6)
            if (
                float(np.mean(np.abs(row_luma[run_start:y] - interior_luma))) < 22.0
                and float(np.mean(np.abs(row_sat[run_start:y] - interior_sat))) < 22.0
            ):
                strip_luma = float(np.mean(row_luma[y:]))
                strip_sat = float(np.mean(row_sat[y:]))
                if (interior_luma < 90.0 and strip_luma - interior_luma >= 45.0) or (
                    strip_sat - interior_sat >= 35.0 and strip_sat >= 50.0
                ):
                    bot_cut = y
                    break
        if bot_cut < h - int(h * 0.03):
            exclusions.append(
                ExcludedRegionSchema(
                    label="toolbar_bottom",
                    reason="Bottom UI toolbar / border strip excluded.",
                    norm_x=0.0,
                    norm_y=round(bot_cut / h, 4),
                    norm_width=1.0,
                    norm_height=round((h - bot_cut) / h, 4),
                )
            )

        if not exclusions:
            return None, []
        ch = max(16, bot_cut - top_cut)
        region = BoardRegionSchema(
            x=0,
            y=top_cut,
            width=w,
            height=ch,
            norm_x=0.0,
            norm_y=round(top_cut / h, 4),
            norm_width=1.0,
            norm_height=round(ch / h, 4),
            polygon_points=[[0, top_cut], [w, top_cut], [w, bot_cut], [0, bot_cut]],
        )
        return region, exclusions

    def detect_and_crop(
        self,
        frame_bgr: np.ndarray,
        manual_override: BoardRegionSchema | None = None,
        prev_frame_bgr: np.ndarray | None = None,
        video_board_region: BoardRegionSchema | None = None,
        video_exclusions: list[ExcludedRegionSchema] | None = None,
        enable_banner_exclusion: bool = True,
        enable_teacher_masking: bool = True,
    ) -> BoardDetectionOutcome:
        if frame_bgr is None or frame_bgr.size == 0:
            raise ValueError("Empty frame image passed to board detection.")

        h, w = frame_bgr.shape[:2]

        # 1. Explicit per-frame or reusable video-level manual board region takes highest priority
        if manual_override is not None:
            x0 = max(0, min(w - 2, int(round(manual_override.norm_x * w))))
            y0 = max(0, min(h - 2, int(round(manual_override.norm_y * h))))
            cw = max(8, min(w - x0, int(round(manual_override.norm_width * w))))
            ch = max(8, min(h - y0, int(round(manual_override.norm_height * h))))
            cropped = frame_bgr[y0 : y0 + ch, x0 : x0 + cw].copy()
            surface = self._classify_surface_crop(cropped)
            occ_mask, cleaned, preview, occ_ratio, occ_exclusions = self._apply_teacher_masking(
                cropped, prev_frame_bgr, enabled=enable_teacher_masking
            )
            region = BoardRegionSchema(
                x=x0,
                y=y0,
                width=cw,
                height=ch,
                norm_x=round(x0 / w, 4),
                norm_y=round(y0 / h, 4),
                norm_width=round(cw / w, 4),
                norm_height=round(ch / h, 4),
                polygon_points=[[x0, y0], [x0 + cw, y0], [x0 + cw, y0 + ch], [x0, y0 + ch]],
            )
            meta = BoardDetectionMetadata(
                surface_type=BoardSurfaceTypeEnum.MANUAL_OVERRIDE,
                board_region=region,
                detection_confidence=1.0,
                detection_method="manual_region_override",
                perspective_corrected=False,
                is_manual_override=True,
                teacher_obscured_flag=occ_ratio >= 0.035,
                board_review_required=occ_ratio >= 0.08,
                exclusion_regions=occ_exclusions,
                occlusion_ratio=round(occ_ratio, 4),
                banner_excluded_ratio=round(max(0.0, 1.0 - (cw * ch) / float(w * h)), 4),
                detection_note=f"User-specified manual board region applied ({surface.value}).",
            )
            return BoardDetectionOutcome(
                cropped_bgr=cropped,
                cleaned_bgr=cleaned,
                metadata=meta,
                occlusion_mask=occ_mask,
                mask_preview_bgr=preview,
                excluded_regions=occ_exclusions,
            )

        # 2. Apply verified video-level static overlay exclusion OR single-frame banner/toolbar detection
        active_exclusions: list[ExcludedRegionSchema] = list(video_exclusions or [])
        crop_region = video_board_region
        method_label = "video_static_overlay_exclusion"

        if crop_region is None and enable_banner_exclusion:
            crop_region, single_exclusions = self._detect_single_frame_board_window(frame_bgr)
            if single_exclusions:
                active_exclusions = single_exclusions
                method_label = "single_frame_banner_toolbar_exclusion"

        if crop_region is not None and enable_banner_exclusion:
            x0 = max(0, min(w - 2, int(round(crop_region.norm_x * w))))
            y0 = max(0, min(h - 2, int(round(crop_region.norm_y * h))))
            cw = max(16, min(w - x0, int(round(crop_region.norm_width * w))))
            ch = max(16, min(h - y0, int(round(crop_region.norm_height * h))))
            cropped = frame_bgr[y0 : y0 + ch, x0 : x0 + cw].copy()
            surface = self._classify_surface_crop(cropped)
            occ_mask, cleaned, preview, occ_ratio, occ_exclusions = self._apply_teacher_masking(
                cropped, prev_frame_bgr, enabled=enable_teacher_masking
            )
            all_excl = active_exclusions + occ_exclusions
            banner_ratio = max(0.0, 1.0 - (cw * ch) / float(max(1, w * h)))
            conf = 0.88 if surface != BoardSurfaceTypeEnum.SMARTBOARD_OR_SLIDE else 0.84
            if occ_ratio >= 0.25:
                conf = min(conf, 0.72)
            region = BoardRegionSchema(
                x=x0,
                y=y0,
                width=cw,
                height=ch,
                norm_x=round(x0 / w, 4),
                norm_y=round(y0 / h, 4),
                norm_width=round(cw / w, 4),
                norm_height=round(ch / h, 4),
                polygon_points=[[x0, y0], [x0 + cw, y0], [x0 + cw, y0 + ch], [x0, y0 + ch]],
            )
            meta = BoardDetectionMetadata(
                surface_type=surface,
                board_region=region,
                detection_confidence=round(conf, 3),
                detection_method=method_label,
                perspective_corrected=False,
                is_manual_override=False,
                teacher_obscured_flag=occ_ratio >= 0.035,
                board_review_required=occ_ratio >= 0.14,
                exclusion_regions=all_excl,
                occlusion_ratio=round(occ_ratio, 4),
                banner_excluded_ratio=round(banner_ratio, 4),
                detection_note=(
                    f"Board-only {surface.value} canvas isolated cleanly"
                    + (f"; excluded {len(active_exclusions)} non-board overlay strip(s)" if active_exclusions else "")
                    + (f"; masked {occ_ratio * 100:.1f}% foreground occlusion." if occ_ratio >= 0.02 else ".")
                ),
            )
            return BoardDetectionOutcome(
                cropped_bgr=cropped,
                cleaned_bgr=cleaned,
                metadata=meta,
                occlusion_mask=occ_mask,
                mask_preview_bgr=preview,
                excluded_regions=all_excl,
            )

        # 3. General single-frame geometric contour / uniform surface detection
        scale = self.ANALYSIS_WIDTH / float(w) if w != self.ANALYSIS_WIDTH else 1.0
        aw = self.ANALYSIS_WIDTH if scale != 1.0 else w
        ah = max(32, int(round(h * scale)))
        small = (
            cv2.resize(frame_bgr, (aw, ah), interpolation=cv2.INTER_AREA)
            if scale != 1.0
            else frame_bgr
        )
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)

        mean_luma = float(np.mean(gray))
        border_strip = np.concatenate(
            [gray[:6, :].ravel(), gray[-6:, :].ravel(), gray[:, :6].ravel(), gray[:, -6:].ravel()]
        )
        border_std = float(np.std(border_strip))
        edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)

        teacher_obscured_hint = self._estimate_teacher_occlusion(small, gray, hsv, prev_frame_bgr)
        quad_candidate = self._find_board_quad(gray, edges, aw, ah)
        surface_type = self._classify_surface(gray, hsv, mean_luma, border_std)

        if quad_candidate is None:
            rect_region = self._find_uniform_board_rect(gray, edges, w, h, scale)
            if rect_region is not None:
                rx, ry, rw, rh, rect_conf = rect_region
                if self._content_preserved_inside(edges, int(rx * scale), int(ry * scale), int(rw * scale), int(rh * scale)):
                    cropped = frame_bgr[ry : ry + rh, rx : rx + rw].copy()
                    occ_mask, cleaned, preview, occ_ratio, occ_exclusions = self._apply_teacher_masking(
                        cropped, prev_frame_bgr, enabled=enable_teacher_masking
                    )
                    occ_flag = teacher_obscured_hint or occ_ratio >= 0.035
                    region = BoardRegionSchema(
                        x=rx,
                        y=ry,
                        width=rw,
                        height=rh,
                        norm_x=round(rx / w, 4),
                        norm_y=round(ry / h, 4),
                        norm_width=round(rw / w, 4),
                        norm_height=round(rh / h, 4),
                        polygon_points=[[rx, ry], [rx + rw, ry], [rx + rw, ry + rh], [rx, ry + rh]],
                    )
                    review_flag = (occ_flag and occ_ratio >= 0.14) or rect_conf < 0.62
                    return BoardDetectionOutcome(
                        cropped_bgr=cropped,
                        cleaned_bgr=cleaned,
                        occlusion_mask=occ_mask,
                        mask_preview_bgr=preview,
                        excluded_regions=occ_exclusions,
                        metadata=BoardDetectionMetadata(
                            surface_type=surface_type,
                            board_region=region,
                            detection_confidence=round(rect_conf, 3),
                            detection_method="uniform_rect_contour",
                            perspective_corrected=False,
                            is_manual_override=False,
                            teacher_obscured_flag=occ_flag,
                            board_review_required=review_flag,
                            exclusion_regions=occ_exclusions,
                            occlusion_ratio=round(occ_ratio, 4),
                            banner_excluded_ratio=round(max(0.0, 1.0 - (rw * rh) / float(w * h)), 4),
                            detection_note=(
                                f"Detected {surface_type.value} region safely via luminance/edge bounding"
                                + (" (foreground occlusion handled)." if occ_flag else ".")
                            ),
                        ),
                    )

            fallback_region = self._full_frame_region(w, h)
            cropped = frame_bgr.copy()
            occ_mask, cleaned, preview, occ_ratio, occ_exclusions = self._apply_teacher_masking(
                cropped, prev_frame_bgr, enabled=enable_teacher_masking
            )
            occ_flag = teacher_obscured_hint or occ_ratio >= 0.035
            conf = 0.92 if surface_type == BoardSurfaceTypeEnum.FULL_SCREEN_DIGITAL else 0.78
            if occ_flag:
                conf = min(conf, 0.58 if occ_ratio >= 0.15 else 0.74)
            return BoardDetectionOutcome(
                cropped_bgr=cropped,
                cleaned_bgr=cleaned,
                occlusion_mask=occ_mask,
                mask_preview_bgr=preview,
                excluded_regions=occ_exclusions,
                metadata=BoardDetectionMetadata(
                    surface_type=surface_type,
                    board_region=fallback_region,
                    detection_confidence=round(conf, 3),
                    detection_method="full_canvas_fallback",
                    perspective_corrected=False,
                    is_manual_override=False,
                    teacher_obscured_flag=occ_flag,
                    board_review_required=occ_flag and occ_ratio >= 0.12,
                    exclusion_regions=occ_exclusions,
                    occlusion_ratio=round(occ_ratio, 4),
                    banner_excluded_ratio=0.0,
                    detection_note=(
                        "Retained full lecture canvas to prevent cropping any board content"
                        + (" (teacher overlap flagged & masked)." if occ_flag else ".")
                    ),
                ),
            )

        pts_small, quad_conf = quad_candidate
        pts_orig = (pts_small / scale).astype("float32")
        ordered = _order_quad_points(pts_orig)

        bx, by, bw, bh = cv2.boundingRect(ordered.astype(np.int32))
        pad_x = int(round(bw * 0.02))
        pad_y = int(round(bh * 0.02))
        px0 = max(0, bx - pad_x)
        py0 = max(0, by - pad_y)
        px1 = min(w, bx + bw + pad_x)
        py1 = min(h, by + bh + pad_y)

        if not self._content_preserved_inside(
            edges, int(px0 * scale), int(py0 * scale), int((px1 - px0) * scale), int((py1 - py0) * scale)
        ):
            full_reg = self._full_frame_region(w, h)
            cropped = frame_bgr.copy()
            occ_mask, cleaned, preview, occ_ratio, occ_exclusions = self._apply_teacher_masking(
                cropped, prev_frame_bgr, enabled=enable_teacher_masking
            )
            occ_flag = teacher_obscured_hint or occ_ratio >= 0.035
            return BoardDetectionOutcome(
                cropped_bgr=cropped,
                cleaned_bgr=cleaned,
                occlusion_mask=occ_mask,
                mask_preview_bgr=preview,
                excluded_regions=occ_exclusions,
                metadata=BoardDetectionMetadata(
                    surface_type=surface_type,
                    board_region=full_reg,
                    detection_confidence=0.65,
                    detection_method="content_guarded_full_canvas",
                    perspective_corrected=False,
                    is_manual_override=False,
                    teacher_obscured_flag=occ_flag,
                    board_review_required=True,
                    exclusion_regions=occ_exclusions,
                    occlusion_ratio=round(occ_ratio, 4),
                    banner_excluded_ratio=0.0,
                    detection_note="Expanded to full frame because writing strokes were detected outside contour.",
                ),
            )

        width_top = float(np.linalg.norm(ordered[1] - ordered[0]))
        width_bot = float(np.linalg.norm(ordered[2] - ordered[3]))
        height_left = float(np.linalg.norm(ordered[3] - ordered[0]))
        height_right = float(np.linalg.norm(ordered[2] - ordered[1]))
        max_w = max(16, int(round(max(width_top, width_bot))))
        max_h = max(16, int(round(max(height_left, height_right))))
        skew_ratio = abs(width_top - width_bot) / max(1.0, max_w) + abs(height_left - height_right) / max(1.0, max_h)

        perspective_applied = False
        if skew_ratio > 0.04 and max_w <= w * 1.1 and max_h <= h * 1.1:
            dst_pts = np.array(
                [[0, 0], [max_w - 1, 0], [max_w - 1, max_h - 1], [0, max_h - 1]],
                dtype="float32",
            )
            matrix = cv2.getPerspectiveTransform(ordered, dst_pts)
            cropped = cv2.warpPerspective(
                frame_bgr, matrix, (max_w, max_h), flags=cv2.INTER_CUBIC
            )
            perspective_applied = True
        else:
            cropped = frame_bgr[py0:py1, px0:px1].copy()

        occ_mask, cleaned, preview, occ_ratio, occ_exclusions = self._apply_teacher_masking(
            cropped, prev_frame_bgr, enabled=enable_teacher_masking
        )
        occ_flag = teacher_obscured_hint or occ_ratio >= 0.035

        region = BoardRegionSchema(
            x=px0,
            y=py0,
            width=max(1, px1 - px0),
            height=max(1, py1 - py0),
            norm_x=round(px0 / w, 4),
            norm_y=round(py0 / h, 4),
            norm_width=round(max(1, px1 - px0) / w, 4),
            norm_height=round(max(1, py1 - py0) / h, 4),
            polygon_points=[[int(round(p[0])), int(round(p[1]))] for p in ordered],
        )
        conf = max(0.0, min(1.0, quad_conf - (0.18 if occ_flag else 0.0)))
        return BoardDetectionOutcome(
            cropped_bgr=cropped,
            cleaned_bgr=cleaned,
            occlusion_mask=occ_mask,
            mask_preview_bgr=preview,
            excluded_regions=occ_exclusions,
            metadata=BoardDetectionMetadata(
                surface_type=surface_type,
                board_region=region,
                detection_confidence=round(conf, 3),
                detection_method="quadrilateral_perspective" if perspective_applied else "quadrilateral_contour",
                perspective_corrected=perspective_applied,
                is_manual_override=False,
                teacher_obscured_flag=occ_flag,
                board_review_required=(occ_flag and occ_ratio >= 0.14) or conf < 0.62,
                exclusion_regions=occ_exclusions,
                occlusion_ratio=round(occ_ratio, 4),
                banner_excluded_ratio=round(max(0.0, 1.0 - (region.width * region.height) / float(w * h)), 4),
                detection_note=(
                    f"Detected {surface_type.value} contour"
                    + (" with perspective correction" if perspective_applied else "")
                    + (" (foreground occlusion handled)." if occ_flag else ".")
                ),
            ),
        )

    @classmethod
    def _apply_teacher_masking(
        cls,
        board_bgr: np.ndarray,
        prev_frame_bgr: np.ndarray | None,
        enabled: bool = True,
    ) -> tuple[np.ndarray | None, np.ndarray, np.ndarray | None, float, list[ExcludedRegionSchema]]:
        """
        Detect solid non-stroke foreground occlusions (teacher torso, skin/face,
        floating UI brush popups) via thick-blob morphological opening so thin
        handwriting strokes (2-8px) are never masked out. Returns original-board
        cleaned image filled smoothly with board background median color.
        """
        if not enabled or board_bgr is None or board_bgr.size == 0:
            return None, board_bgr.copy(), None, 0.0, []

        bh, bw = board_bgr.shape[:2]
        gray = cv2.cvtColor(board_bgr, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(board_bgr, cv2.COLOR_BGR2HSV)
        ycrcb = cv2.cvtColor(board_bgr, cv2.COLOR_BGR2YCrCb)
        mean_luma = float(np.mean(gray))
        is_dark_board = mean_luma < 125.0

        # Thick solid object kernel: destroys thin chalk/pen text while keeping torso/UI boxes
        k_size = max(11, int(round(min(bh, bw) * 0.032)) | 1)
        k_size = min(23, k_size)
        open_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_size, k_size))

        if is_dark_board:
            solid_cand = ((hsv[:, :, 2] >= 135) & (hsv[:, :, 1] <= 75)).astype(np.uint8) * 255
        else:
            solid_cand = (hsv[:, :, 2] <= 80).astype(np.uint8) * 255

        solid_opened = cv2.morphologyEx(solid_cand, cv2.MORPH_OPEN, open_kernel)

        # Skin detector for face/arms/hands (thick blobs only, excluding thin orange chalk)
        skin_raw = cv2.inRange(ycrcb, np.array([0, 133, 77]), np.array([255, 178, 128]))
        skin_opened = cv2.morphologyEx(
            skin_raw,
            cv2.MORPH_OPEN,
            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)),
        )

        # Keep only plausible person/UI connected components (touching lower boundary or >= 0.8% area)
        mask = np.zeros((bh, bw), dtype=np.uint8)
        excl_regions: list[ExcludedRegionSchema] = []
        torso_boxes: list[tuple[int, int, int, int]] = []

        for source_mask, min_area_ratio, label_prefix in (
            (solid_opened, 0.009, "teacher_or_ui_occlusion"),
            (skin_opened, 0.0025, "teacher_skin_occlusion"),
        ):
            num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(source_mask)
            for lbl in range(1, num_labels):
                x, y, cw, ch, area = stats[lbl]
                area_ratio = area / float(bh * bw)
                touches_bottom = (y + ch) >= int(bh * 0.86)
                if area_ratio < min_area_ratio and not (touches_bottom and area_ratio >= 0.004):
                    continue
                comp = (labels == lbl).astype(np.uint8) * 255
                # Recover interior icons inside solid UI palette boxes (e.g. brush palette swatches)
                comp = cv2.morphologyEx(comp, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (17, 17)))
                dil_k = 11 if touches_bottom else 9
                comp = cv2.dilate(comp, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dil_k, dil_k)), iterations=1)
                mask = cv2.bitwise_or(mask, comp)
                if touches_bottom or label_prefix == "teacher_skin_occlusion":
                    torso_boxes.append((x, y, cw, ch))
                excl_regions.append(
                    ExcludedRegionSchema(
                        label=label_prefix,
                        reason="Foreground teacher body/UI widget masked non-destructively during OCR.",
                        norm_x=round(max(0.0, x / bw), 4),
                        norm_y=round(max(0.0, y / bh), 4),
                        norm_width=round(min(1.0 - x / bw, max(0.01, cw / bw)), 4),
                        norm_height=round(min(1.0 - y / bh, max(0.01, ch / bh)), 4),
                    )
                )

        # Estimate connected dark head/hair cap immediately above detected skin/torso if dark board/bright head
        if torso_boxes:
            for tx, ty, tw, th in torso_boxes:
                if ty > int(bh * 0.18) and tw >= int(bw * 0.06):
                    # Dark hair crown directly above white shirt/face inside horizontal torso span
                    hx0 = max(0, tx)
                    hx1 = min(bw, tx + tw)
                    hy0 = max(0, ty - int(bh * 0.30))
                    hy1 = min(bh, ty + 12)
                    if hy1 > hy0 and hx1 > hx0:
                        head_patch = gray[hy0:hy1, hx0:hx1]
                        dark_head = (head_patch < (32 if is_dark_board else 65)).astype(np.uint8) * 255
                        dark_opened = cv2.morphologyEx(
                            dark_head,
                            cv2.MORPH_OPEN,
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)),
                        )
                        mask[hy0:hy1, hx0:hx1] = cv2.bitwise_or(mask[hy0:hy1, hx0:hx1], dark_opened)

        occ_ratio = float(np.count_nonzero(mask)) / float(max(1, bh * bw))
        if occ_ratio < 0.008 or occ_ratio > 0.72:
            # Never mask >72% of board (e.g. dark hair on a completely dark background or webcam portrait)
            if occ_ratio > 0.72:
                return None, board_bgr.copy(), None, occ_ratio, excl_regions
            return None, board_bgr.copy(), None, 0.0, []

        # Paint masked foreground pixels with local median board background color
        clean_pixels = board_bgr[mask == 0]
        if clean_pixels.size > 0:
            bg_bgr = np.median(clean_pixels, axis=0).astype(np.uint8)
        else:
            bg_bgr = np.array([30, 32, 34] if is_dark_board else [242, 242, 242], dtype=np.uint8)

        cleaned = board_bgr.copy()
        cleaned[mask > 0] = bg_bgr

        preview = board_bgr.copy()
        overlay_color = np.zeros_like(preview)
        overlay_color[:, :] = (40, 75, 245)  # warm red/amber highlight on BGR mask
        masked_idx = mask > 0
        preview[masked_idx] = cv2.addWeighted(preview, 0.45, overlay_color, 0.55, 0)[masked_idx]

        return mask, cleaned, preview, occ_ratio, excl_regions

    @staticmethod
    def _classify_surface_crop(crop_bgr: np.ndarray) -> BoardSurfaceTypeEnum:
        gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
        mean_luma = float(np.mean(gray))
        sat_mean = float(np.mean(hsv[:, :, 1]))
        if mean_luma <= 85.0:
            return BoardSurfaceTypeEnum.BLACKBOARD
        if mean_luma >= 175.0 and sat_mean < 45.0:
            return BoardSurfaceTypeEnum.WHITEBOARD
        return BoardSurfaceTypeEnum.SMARTBOARD_OR_SLIDE

    @staticmethod
    def _full_frame_region(w: int, h: int) -> BoardRegionSchema:
        return BoardRegionSchema(
            x=0,
            y=0,
            width=w,
            height=h,
            norm_x=0.0,
            norm_y=0.0,
            norm_width=1.0,
            norm_height=1.0,
            polygon_points=[[0, 0], [w, 0], [w, h], [0, h]],
        )

    @staticmethod
    def _classify_surface(
        gray: np.ndarray, hsv: np.ndarray, mean_luma: float, border_std: float
    ) -> BoardSurfaceTypeEnum:
        sat_mean = float(np.mean(hsv[:, :, 1]))
        if mean_luma <= 85.0:
            return BoardSurfaceTypeEnum.BLACKBOARD
        if border_std < 18.0 and mean_luma >= 185.0:
            return BoardSurfaceTypeEnum.FULL_SCREEN_DIGITAL
        if mean_luma < 110.0:
            return BoardSurfaceTypeEnum.BLACKBOARD
        if mean_luma >= 175.0 and sat_mean < 45.0:
            return BoardSurfaceTypeEnum.WHITEBOARD
        return BoardSurfaceTypeEnum.SMARTBOARD_OR_SLIDE

    @staticmethod
    def _content_preserved_inside(
        edges: np.ndarray, ax: int, ay: int, aw_box: int, ah_box: int
    ) -> bool:
        total_edges = float(np.count_nonzero(edges))
        if total_edges < 40.0:
            return True
        eh, ew = edges.shape[:2]
        x0 = max(0, ax)
        y0 = max(0, ay)
        x1 = min(ew, ax + aw_box)
        y1 = min(eh, ay + ah_box)
        inside_edges = float(np.count_nonzero(edges[y0:y1, x0:x1]))
        return (inside_edges / total_edges) >= 0.85

    @staticmethod
    def _find_board_quad(
        gray: np.ndarray, edges: np.ndarray, aw: int, ah: int
    ) -> tuple[np.ndarray, float] | None:
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
        closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        frame_area = float(aw * ah)

        best_quad: np.ndarray | None = None
        best_score = 0.0
        for cnt in sorted(contours, key=cv2.contourArea, reverse=True)[:8]:
            area = float(cv2.contourArea(cnt))
            area_ratio = area / frame_area
            if area_ratio < 0.25 or area_ratio > 0.985:
                continue
            peri = cv2.arcLength(cnt, True)
            approx = cv2.approxPolyDP(cnt, 0.025 * peri, True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                pts = approx.reshape(4, 2).astype("float32")
                bx, by, bw, bh = cv2.boundingRect(approx)
                aspect = bw / max(1.0, float(bh))
                if 0.8 <= aspect <= 3.5:
                    rect_fill = area / float(max(1, bw * bh))
                    if rect_fill >= 0.72:
                        score = min(0.95, 0.55 + 0.35 * rect_fill * min(1.0, area_ratio * 1.3))
                        if score > best_score:
                            best_score = score
                            best_quad = pts
        if best_quad is not None:
            return best_quad, best_score
        return None

    @staticmethod
    def _find_uniform_board_rect(
        gray: np.ndarray, edges: np.ndarray, orig_w: int, orig_h: int, scale: float
    ) -> tuple[int, int, int, int, float] | None:
        ah, aw = gray.shape[:2]
        blur = cv2.GaussianBlur(gray, (9, 9), 0)
        mean_luma = float(np.mean(blur))
        if mean_luma >= 150.0:
            _, mask = cv2.threshold(blur, 155, 255, cv2.THRESH_BINARY)
        elif mean_luma <= 110.0:
            _, mask = cv2.threshold(blur, 110, 255, cv2.THRESH_BINARY_INV)
        else:
            return None

        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11))
        cleaned = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(cleaned, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return None

        largest = max(contours, key=cv2.contourArea)
        area_ratio = cv2.contourArea(largest) / float(aw * ah)
        if area_ratio < 0.30 or area_ratio > 0.96:
            return None

        bx, by, bw, bh = cv2.boundingRect(largest)
        fill = cv2.contourArea(largest) / float(max(1, bw * bh))
        if fill < 0.72:
            return None

        px0 = max(0, int(round((bx - bw * 0.02) / scale)))
        py0 = max(0, int(round((by - bh * 0.02) / scale)))
        px1 = min(orig_w, int(round((bx + bw * 1.02) / scale)))
        py1 = min(orig_h, int(round((by + bh * 1.02) / scale)))
        if (px1 - px0) >= int(orig_w * 0.94) and (py1 - py0) >= int(orig_h * 0.94):
            return None
        conf = min(0.88, 0.50 + 0.38 * fill)
        return px0, py0, max(16, px1 - px0), max(16, py1 - py0), conf

    @staticmethod
    def _estimate_teacher_occlusion(
        small_bgr: np.ndarray,
        gray: np.ndarray,
        hsv: np.ndarray,
        prev_frame_bgr: np.ndarray | None,
    ) -> bool:
        ah, aw = gray.shape[:2]
        lower = hsv[int(ah * 0.25) :, :, :]
        skin_mask = cv2.inRange(lower, np.array([0, 35, 50]), np.array([25, 190, 255]))
        skin_ratio = float(np.count_nonzero(skin_mask)) / float(max(1, skin_mask.size))

        if prev_frame_bgr is not None and prev_frame_bgr.size > 0:
            prev_small = cv2.resize(prev_frame_bgr, (aw, ah), interpolation=cv2.INTER_AREA)
            prev_gray = cv2.cvtColor(prev_small, cv2.COLOR_BGR2GRAY)
            diff = cv2.absdiff(prev_gray, gray)
            motion_ratio = float(np.count_nonzero(diff > 32)) / float(diff.size)
            if motion_ratio > 0.14 and skin_ratio > 0.03:
                return True

        if skin_ratio > 0.085:
            return True
        return False
