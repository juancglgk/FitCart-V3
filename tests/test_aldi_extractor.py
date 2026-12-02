import unittest
try:
    import pymupdf as fitz
except ImportError:
    import fitz

from aldi_extractor import extract_page


class TestAldiExtractor(unittest.TestCase):
    def make_page(self, text):
        doc = fitz.open()
        page = doc.new_page(width=481.89, height=841.89)
        page.insert_textbox(fitz.Rect(25, 100, 230, 250), text, fontsize=11)
        return doc, page

    def test_detects_food_product_with_quantity_and_unit_price(self):
        doc, page = self.make_page(
            "SPECIAL\nCigalas enteras\n400 g (16.23 €/kg)"
        )
        try:
            result = extract_page(page, 12)
            self.assertTrue(any("Cigalas enteras" in x["name_or_description"] for x in result))
        finally:
            doc.close()

    def test_detects_food_product_name_without_quantity(self):
        doc, page = self.make_page("Calabacín\nOrigen: España\nA granel")
        try:
            result = extract_page(page, 5)
            self.assertTrue(any("Calabacín" in x["name_or_description"] for x in result))
        finally:
            doc.close()

    def test_excludes_non_food_personal_care(self):
        doc, page = self.make_page("NIVEA\nCrema hidratante\n150 ml")
        try:
            result = extract_page(page, 9)
            self.assertEqual(result, [])
        finally:
            doc.close()

    def test_excludes_section_heading(self):
        doc, page = self.make_page("Carnes")
        try:
            self.assertEqual(extract_page(page, 10), [])
        finally:
            doc.close()

    def test_separates_retail_price_from_unit_price(self):
        doc, page = self.make_page("Champiñones\n300 g (3.63 /kg)\n1.09")
        try:
            result = extract_page(page, 5)
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["retail_price_candidates"], ["1.09"])
        finally:
            doc.close()

    def test_candidate_is_marked_for_visual_validation(self):
        doc, page = self.make_page("Redondo de pollo\n600 g (9.48 €/kg)")
        try:
            result = extract_page(page, 10)
            self.assertEqual(result[0]["review_status"], "needs_visual_validation")
            self.assertIn("bbox", result[0])
        finally:
            doc.close()


if __name__ == "__main__":
    unittest.main()


class TestPaginas(unittest.TestCase):
    def test_parse_pages(self):
        import aldi_extractor as ae
        self.assertEqual(ae.parse_pages("all", 4), [1, 2, 3, 4])
        self.assertEqual(ae.parse_pages("5,8", 10), [5, 8])
        self.assertEqual(ae.parse_pages("2-4,9", 10), [2, 3, 4, 9])

    def test_cabecera_de_vigencia_cualquier_semana(self):
        import aldi_extractor as ae
        self.assertFalse(ae.is_food_candidate("mié. 2/12 – dom. 6/12 pollo"))
        self.assertFalse(ae.is_food_candidate("lun. 7/12 – dom. 13/12"))
