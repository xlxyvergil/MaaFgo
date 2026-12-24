import sys
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import ValidationError

from planner import EXAMPLES, Plan, analyze


class Planning(unittest.TestCase):
    def test_profiles(self):
        for key, raid, runs in [("入坑", "术", 32), ("中登", "弓", 55), ("老登", "狂", 100)]:
            out = analyze(Plan(materials=EXAMPLES[key]))
            self.assertEqual(out["sequence"], [{"raid": raid, "runs": runs}])
            self.assertEqual(out["gross_ap"], 40*runs)
            self.assertEqual(out["unallocated"], 100-runs)

    def test_future_not_in_stock(self):
        data = {"祸骨": dict(stock=9, floor=10, training=30, future=80)}
        result = analyze(Plan(materials=data))
        self.assertEqual(result["runs"]["狂"], 1)
        self.assertLess(result["materials"]["祸骨"]["expected_stock"], 11)

    def test_caps_and_unknowns(self):
        data = dict(EXAMPLES["入坑"], 龙之逆鳞={"now": 4})
        out = analyze(Plan(materials=data, available={"术": 4}))
        self.assertEqual(out["runs"], {"术": 4})
        self.assertEqual(out["materials"]["龙之逆鳞"]["available_sources"], [])
        self.assertEqual(out["unallocated"], 96)

    def test_hourly(self):
        args = dict(materials={"祸骨": {"now": 100}, "悠久果实": {"now": 100}},
                    available={"狂": 10, "弓": 10}, seconds={"狂": 200, "弓": 50})
        self.assertEqual(analyze(Plan(**args))["sequence"][0]["raid"], "狂")
        self.assertEqual(analyze(Plan(**args, by_hour=True))["sequence"][0]["raid"], "弓")

    def test_bad_options(self):
        for options in [dict(batch=0), dict(by_hour=True), dict(available={}),
                        dict(weights=[10]*5), dict(runs=-1), dict(token="fake")]:
            with self.assertRaises(ValidationError):
                Plan(materials=EXAMPLES["入坑"], **options)


class Transport(unittest.IsolatedAsyncioTestCase):
    async def test_stdio(self):
        script = Path(__file__).resolve().with_name("server.py")
        params = StdioServerParameters(command=sys.executable, args=[str(script)])
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listing = await session.list_tools()
                self.assertEqual({t.name for t in listing.tools}, {"raid_plan", "raid_reference"})
                data = await session.call_tool("raid_reference", {})
                self.assertFalse(data.isError)
                result = await session.call_tool("raid_plan", {"plan": {"materials": EXAMPLES["中登"]}})
                self.assertFalse(result.isError)
                self.assertEqual(result.structuredContent["runs"]["弓"], 55)
