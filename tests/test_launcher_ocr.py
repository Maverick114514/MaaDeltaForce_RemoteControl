from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace

from agent.launcher_ocr import MaaTextLocator, hits_containing_from_ocr, hits_from_ocr


class LauncherOcrTests(unittest.TestCase):
    def test_returns_only_normalized_exact_label_matches_with_box_fields(self) -> None:
        results = [
            SimpleNamespace(text=" 启动游戏 ", box=[100, 200, 160, 48], score=0.95),
            SimpleNamespace(text="启动游戏", box=[10, 20, 30, 40], score=0.5),
            SimpleNamespace(text="立即启动游戏", box=[1, 2, 3, 4], score=0.9),
            SimpleNamespace(text="更新中", box=[5, 6, 7, 8], score=0.8),
            SimpleNamespace(text="开始游戏", box=None, score=0.8),
        ]

        hits = hits_from_ocr(results, ["启动游戏"], (1280, 720))

        self.assertEqual(len(hits), 2)
        first = hits[0]
        self.assertEqual(first.text, "启动游戏")
        self.assertEqual((first.x, first.y, first.width, first.height), (100, 200, 160, 48))
        self.assertEqual((first.image_width, first.image_height), (1280, 720))
        self.assertAlmostEqual(first.score, 0.95)
        self.assertEqual(
            (hits[1].x, hits[1].y, hits[1].width, hits[1].height),
            (10, 20, 30, 40),
        )

    def test_normalizes_fullwidth_and_inner_whitespace_labels(self) -> None:
        results = [
            SimpleNamespace(text="启 动 游 戏", box=[1, 2, 3, 4], score=1.0),
            SimpleNamespace(text="确 认 退 出", box=[5, 6, 7, 8], score=1.0),
        ]

        hits = hits_from_ocr(results, ["启动游戏", "确认退出"], (1280, 720))

        self.assertEqual([hit.text for hit in hits], ["启动游戏", "确认退出"])

    def test_rejects_invalid_image_size_or_invalid_box(self) -> None:
        results = [SimpleNamespace(text="启动游戏", box=[1, 2, 3, 4], score=1.0)]
        self.assertEqual(hits_from_ocr(results, ["启动游戏"], (0, 720)), [])
        self.assertEqual(
            hits_from_ocr(
                [SimpleNamespace(text="启动游戏", box=[1, 2, 0, 4], score=1.0)],
                ["启动游戏"],
                (1280, 720),
            ),
            [],
        )
        self.assertEqual(hits_from_ocr(results, [], (1280, 720)), [])

    def test_containing_matches_login_failure_texts(self) -> None:
        results = [
            SimpleNamespace(text="登录已失效，请重新登录", box=[10, 20, 300, 40], score=0.9),
            SimpleNamespace(text="开始游戏", box=[100, 200, 160, 48], score=0.95),
        ]

        hits = hits_containing_from_ocr(results, ["登录失效", "重新登录"], (1400, 720))

        self.assertEqual([hit.text for hit in hits], ["登录已失效,请重新登录"])

    def test_close_releases_cached_maa_objects(self) -> None:
        locator = MaaTextLocator(Path("resource"))
        locator._tasker = object()
        locator._controller = object()
        locator._resource = object()
        locator._hwnd = 501

        locator.close()

        self.assertIsNone(locator._tasker)
        self.assertIsNone(locator._controller)
        self.assertIsNone(locator._resource)
        self.assertIsNone(locator._hwnd)


if __name__ == "__main__":
    unittest.main()
