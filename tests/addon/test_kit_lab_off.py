"""A tool of a lab module's capability while the game has the module switched off (mcp/kit.py lab_off): the refusal
names the module and says only the player switches it on, instead of "not available now"."""
import unittest

from wuxianworkshop.mcp.kit import lab_off

MANIFEST = {"lab": [{"id": "state", "title": "状态树", "on": True}, {"id": "sm", "title": "状态机", "on": False}]}


class LabOff(unittest.TestCase):
    def test_a_module_that_is_off(self):
        text = lab_off(MANIFEST, "wk_lab_sm_post")
        self.assertTrue(text.startswith("lab_off: wk_lab_sm_post is a capability of the lab module sm (状态机)"))
        self.assertIn("only the player switches it on (/wk, the page 实验室)", text)

    def test_on_another_tool_or_no_lab(self):
        self.assertIsNone(lab_off(MANIFEST, "wk_lab_state_get"))           # on: the usual answer
        self.assertIsNone(lab_off(MANIFEST, "wk_lab_smx_post"))            # no such module
        self.assertIsNone(lab_off(MANIFEST, "wk_guide_tree"))
        self.assertIsNone(lab_off({}, "wk_lab_sm_post"))                   # a WuxianKit without a lab
        self.assertIsNone(lab_off(None, "wk_lab_sm_post"))


if __name__ == "__main__":
    unittest.main()
