from __future__ import annotations

import json
from pathlib import Path
import struct
import unittest


ROOT = Path(__file__).resolve().parent
PIPELINE_PATH = ROOT / "assets/resource/base/pipeline/自动战斗_特殊技能.json"
IMAGE_ROOT = ROOT / "assets/resource/base/image"


class SpecialSkillOptionPipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pipeline = json.loads(PIPELINE_PATH.read_text(encoding="utf-8"))
        cn_path = ROOT / "assets/resource/cn/pipeline" / PIPELINE_PATH.name
        cls.cn = json.loads(cn_path.read_text(encoding="utf-8"))

    def test_target_waits_before_routing_and_click_then_accelerates_immediately(self):
        router = self.pipeline["战斗_技能目标子屏"]
        self.assertNotIn("action", router)
        self.assertEqual((router["pre_delay"], router["post_delay"]), (0, 50))
        for slot in range(1, 4):
            click = self.pipeline[f"战斗_技能目标子屏_选从者{slot}"]
            self.assertEqual(click["pre_delay"], 50)
            self.assertEqual(click["post_delay"], 0)
            self.assertEqual(click["next"], ["战斗_技能末步加速"])
        self.assertEqual(self.pipeline["战斗_技能末步加速"]["pre_delay"], 0)

    def test_bb_dubai_checks_both_cards_and_title_before_choice(self) -> None:
        prefix = "战斗_BB迪拜3技能_"
        options = [prefix + label + "宝具选择" for label in ("攻击", "防御")]
        menu = self.pipeline[prefix + "宝具类型选择"]
        self.assertEqual(menu["recognition"]["type"], "And")
        self.assertEqual(menu["recognition"]["param"]["all_of"],
                         ["战斗_宝具类型选择_标题", *options])
        self.assertEqual(menu["next"], options[:1])
        title = self.pipeline["战斗_宝具类型选择_标题图"]["recognition"]["param"]
        for option, x in zip(options, (485, 797)):
            node = self.pipeline[option]
            image, text = node["recognition"]["param"]["any_of"]
            self.assertEqual(image["recognition"]["type"], "TemplateMatch")
            params = image["recognition"]["param"]
            self.assertEqual(text["recognition"]["param"]["roi"], params["roi"])
            left, top, width, height = params["roi"]
            self.assertTrue(left < x < left + width and top < 522 < top + height)
            self.assertLess(width, 300)
            self.assertIs(node["action"]["param"]["target"], True)
            # 标签可以命中，但点在标签上不会切换宝具。点击其上方的卡面。
            self.assertEqual(node["action"]["param"]["target_offset"], [0, -120, 0, 0])
            for item in (title, params):
                for layer in ("base", "cn"):
                    self.assertTrue((ROOT / "assets/resource" / layer / "image" / item["template"]).is_file())

    def test_cn_choice_positions_require_skill_icon_and_full_button_row(self) -> None:
        for skill, labels in (
            ("梵高矿工1", ("Quick", "Arts", "Buster")),
            ("夏洛特3", ("Arts", "暴击威力", "宝具威力")),
            ("安哥拉曼纽3", ("无毅力", "50%毅力", "1HP毅力")),
            ("但丁2", ("天国Arts", "地狱Buster")),
        ):
            xs = (537, 769, 1000) if len(labels) == 3 else (640, 960)
            for label, x in zip(labels, xs):
                name = f"战斗_{skill}技能_{label}选择"
                self.assertIn(name, self.pipeline)
                node = self.cn[name]
                self.assertEqual(node["action"]["param"]["target"], [x, 422])
                icon, layout, *checks = node["recognition"]["param"]["all_of"]
                params = self.cn[icon]["recognition"]["param"]
                self.assertTrue((ROOT / "assets/resource/cn/image" / params["template"]).is_file())
                edges = self.cn[layout]["recognition"]["param"]["all_of"]
                self.assertEqual(len(edges), len(labels) + 1)
                self.assertTrue(all(edge["recognition"]["param"]["method"] == 10001 for edge in edges))
                if skill == "夏洛特3":  # 岸波白野与夏洛特共用图标和三选一布局。
                    self.assertEqual(self.cn[checks[0]]["recognition"]["param"]["expected"], ["^技提升$"])

    def test_alternate_options_match_templates_before_local_ocr(self) -> None:
        for name in ("玉兔2技能_单体宝具", "岸波白野3技能_地之力", "岸波白野3技能_人之力",
                     "静希草十郎3技能_绿卡", "静希草十郎3技能_蓝卡", "巴格斯特3技能_单体宝具"):
            node = self.pipeline[f"战斗_{name}选择"]
            image, text = (item["recognition"] for item in node["recognition"]["param"]["any_of"])
            self.assertEqual((image["type"], text["type"]), ("TemplateMatch", "OCR"))
            self.assertTrue((IMAGE_ROOT / image["param"]["template"]).is_file())
            self.assertLess(text["param"]["roi"][2], 350)
            if name.startswith("巴格斯特"):
                pattern = text["param"]["expected"][0]
                self.assertRegex("单体化", pattern)
                self.assertNotRegex("不单体化", pattern)

    def test_hakuno_and_barghest_have_distinct_localized_buttons(self) -> None:
        for name in ("岸波白野3技能_天之力", "岸波白野3技能_地之力", "岸波白野3技能_人之力",
                     "巴格斯特3技能_全体宝具", "巴格斯特3技能_单体宝具"):
            recognition = self.pipeline[f"战斗_{name}选择"]["recognition"]
            if recognition["type"] == "Or":
                recognition = recognition["param"]["any_of"][0]["recognition"]
            template = recognition["param"]["template"]
            jp = IMAGE_ROOT / template
            cn = ROOT / "assets/resource/cn/image" / template
            self.assertNotEqual(jp.read_bytes(), cn.read_bytes(), name)

    def test_miner_van_gogh_clicks_button_centers(self) -> None:
        for label, x in zip(("Quick", "Arts", "Buster"), (537, 769, 1000)):
            node = self.pipeline[f"战斗_梵高矿工1技能_{label}选择"]
            self.assertEqual(node["action"]["param"]["target"], [x, 422])

    def test_all_new_select_add_info_options_are_declared(self) -> None:
        expected_groups = {
            "马嘶": ["无敌选择", "毅力选择"],
            "梵高矿工": ["Quick选择", "Arts选择", "Buster选择"],
            "莉莉丝": ["不赋予选择", "赋予选择"],
            "普雷拉蒂": ["不换形态选择", "换形态选择"],
            "夏洛特": ["Arts选择", "暴击威力选择", "宝具威力选择"],
            "芙萝拉": ["通常状态选择", "冥界之花园状态选择"],
            "安哥拉曼纽": ["无毅力选择", "50%毅力选择", "1HP毅力选择"],
            "但丁": ["天国Arts选择", "地狱Buster选择"],
        }
        for servant, suffixes in expected_groups.items():
            matches = [name for name in self.pipeline if f"战斗_{servant}" in name]
            for suffix in suffixes:
                self.assertTrue(
                    any(name.endswith(suffix) for name in matches),
                    f"missing {servant} option {suffix}",
                )

    def test_exactly_one_fixed_default_per_new_skill_is_in_root(self) -> None:
        root_next = self.pipeline["战斗_特殊技能处理"]["next"]
        defaults = [
            "战斗_马嘶1技能_无敌选择",
            "战斗_梵高矿工1技能_Arts选择",
            "战斗_莉莉丝3技能_不赋予选择",
            "战斗_普雷拉蒂1技能_不换形态选择",
            "战斗_夏洛特3技能_Arts选择",
            "战斗_芙萝拉3技能_通常状态选择",
            "战斗_安哥拉曼纽3技能_50%毅力选择",
            "战斗_但丁2技能_天国Arts选择",
        ]
        for node in defaults:
            self.assertEqual(root_next.count(node), 1)
        self.assertLess(
            max(root_next.index(node) for node in defaults),
            root_next.index("战斗_技能目标子屏"),
        )
        self.assertLess(
            root_next.index("战斗_技能目标子屏"),
            root_next.index("战斗_特殊技能_无覆盖层"),
        )

    def test_verified_jp_templates_exist(self) -> None:
        verified_nodes = [
            name
            for name in self.pipeline
            if any(
                key in name
                for key in (
                    "战斗_马嘶1技能", "战斗_梵高矿工1技能",
                    "战斗_莉莉丝3技能", "战斗_普雷拉蒂1技能",
                    "战斗_芙萝拉3技能",
                )
            )
        ]
        self.assertEqual(len(verified_nodes), 11)
        for name in verified_nodes:
            recognition = self.pipeline[name]["recognition"]
            self.assertEqual(recognition["type"], "TemplateMatch")
            template = recognition["param"]["template"]
            path = IMAGE_ROOT / template
            self.assertTrue(path.is_file(), template)
            with path.open("rb") as stream:
                self.assertEqual(stream.read(8), b"\x89PNG\r\n\x1a\n")
                length = struct.unpack(">I", stream.read(4))[0]
                self.assertEqual(stream.read(4), b"IHDR")
                self.assertEqual(length, 13)
                width, height = struct.unpack(">II", stream.read(8))
            self.assertEqual(
                (width, height), tuple(recognition["param"]["roi"][2:]), template
            )

    def test_charlotte_templates_and_japanese_ocr_fallback(self) -> None:
        for label, text, x, keyword_roi in (
            ("Arts", "Artsアップ", 537, [420, 380, 140, 84]),
            ("暴击威力", "クリティカル威力アップ", 769, [646, 380, 158, 84]),
            ("宝具威力", "宝具威力アップ", 1000, [878, 380, 164, 84]),
        ):
            node = self.pipeline[f"战斗_夏洛特3技能_{label}选择"]
            image, ocr = (item["recognition"] for item in node["recognition"]["param"]["any_of"])
            self.assertEqual((image["type"], ocr["type"]), ("TemplateMatch", "OCR"))
            self.assertTrue((IMAGE_ROOT / image["param"]["template"]).is_file())
            self.assertEqual(ocr["param"]["expected"], [text])
            # 模板只查关键词，OCR 需要完整按钮文字，包含右侧的「アップ」。
            self.assertEqual(image["param"]["roi"], keyword_roi)
            self.assertEqual(ocr["param"]["roi"], [x - 112, 380, 224, 84])
            self.assertEqual(node["action"]["param"]["target"], [x, 422])

    def test_unverified_options_use_exact_japanese_ocr_labels(self) -> None:
        expected = {
            "战斗_安哥拉曼纽3技能_无毅力选择": "ガッツなし",
            "战斗_安哥拉曼纽3技能_50%毅力选择": "ガッツ50%回復",
            "战斗_安哥拉曼纽3技能_1HP毅力选择": "ガッツ1回復",
            "战斗_但丁2技能_天国Arts选择": "天国化(Arts強化)",
            "战斗_但丁2技能_地狱Buster选择": "地獄化(Buster強化)",
        }
        for node, label in expected.items():
            recognition = self.pipeline[node]["recognition"]
            self.assertEqual(recognition["type"], "OCR")
            self.assertIn(label, recognition["param"]["expected"])


if __name__ == "__main__":
    unittest.main()
