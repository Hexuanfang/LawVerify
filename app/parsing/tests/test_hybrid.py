from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PIL import Image

from parsing.adapter.glm_ocr import Crop, VisualSource, crop_image, response_blocks
from parsing.adapter.hybrid_regions import (Block, Grid, GridCell, Line, PageView,
                                            Region, local_pages, parse_table)
from parsing.adapter.merge import merge_region
from parsing.adapter.quality import classify, inspect, plan_regions


class HybridTests(TestCase):
    def test_legal_context_and_scan_overlap(self):
        page = PageView(1, lines=[Line((.1, .05, .6, .09), "民事判决书", False),
                                  Line((.1, .13, .9, .2), "原告提交银行流水证明其诉讼主张", False)],
                        media="native_text")
        kind = classify(page)
        self.assertEqual(kind.business, "legal_prose")
        self.assertEqual(plan_regions(page, kind, []), [])
        page.media = "scan"
        self.assertEqual(plan_regions(page, classify(page), [])[0].bbox, (0, 0, 1, 1))

    def test_type_and_confidence_independence(self):
        record = {"document": {"pages": {"1": {"size": {"width": 100, "height": 100}}}},
                  "lines": {"1": [{"bbox": [.1, .1, .8, .2], "text": "ACCOUNT STATEMENT", "from_ocr": True}]}}
        first = local_pages(record, 1, ["raster_unknown"])[0]
        record["confidence"] = {"ocr_score": 1, "layout_score": 1}
        second = local_pages(record, 1, ["raster_unknown"])[0]
        self.assertEqual(classify(first), classify(second))
        self.assertEqual(classify(second).business, "bank_statement")
        self.assertEqual(plan_regions(first, classify(first), inspect(first, classify(first), True)),
                         plan_regions(second, classify(second), inspect(second, classify(second), True)))

    def test_missing_numeric_grid_has_real_region(self):
        lines = []
        for row in range(3):
            t = .3 + row * .045
            lines.extend([Line((.1, t, .3, t + .03), f"row {row}", True),
                          Line((.4, t, .5, t + .03), "100.00", True),
                          Line((.7, t, .8, t + .03), "200.00", True)])
        page = PageView(1, [Block(1, (.1, .05, .5, .1), "title", "text", "普通正文", 0)], lines, "native_text")
        issues = inspect(page, classify(page), True)
        issue = next(i for i in issues if i.rule == "numeric_grid_missing_rows")
        for observed, expected in zip(issue.bbox, (.1, .3, .8, .42), strict=True):
            self.assertAlmostEqual(observed, expected)
        self.assertTrue(plan_regions(page, classify(page), issues))

    def test_crop_coordinates_round_trip_and_wrong_dialect(self):
        image = Image.new("RGB", (1000, 800), "white")
        crop = crop_image(image, Region(2, (.2, .25, .6, .75), ("table",)))
        response = {"data_info": {"num_pages": 1, "pages": [{"width": 400, "height": 400}]},
                    "layout_details": [[{"index": 0, "label": "text", "bbox_2d": [100, 100, 200, 300],
                                         "width": 400, "height": 400, "content": "example"}]]}
        block = response_blocks(response, crop, "test")[0]
        self.assertEqual(block.page, 2)
        for a, b in zip(block.bbox, (.3, .375, .4, .625)):
            self.assertAlmostEqual(a, b)
        response["layout_details"][0][0]["bbox_2d"] = [.1, .1, .9, .9]
        with self.assertRaises(ValueError):
            response_blocks(response, crop, "test")

    def test_small_crop_resamples_without_expanding_authorized_bounds(self):
        image = Image.new("RGB", (1000, 1000), "white")
        region = Region(1, (.2, .2, .25, .25), ("small_text",))
        crop = crop_image(image, region)
        self.assertEqual(crop.bbox, region.bbox)
        self.assertEqual((crop.width, crop.height), (256, 256))

    def test_table_spans_and_unsafe_html(self):
        grid = parse_table('<table><tr><th rowspan="2">A</th><th>B</th></tr><tr><td>10</td></tr></table>')
        self.assertEqual((grid.rows, grid.cols), (2, 2))
        self.assertEqual(grid.cells[-1].col, 1)
        self.assertEqual(parse_table(grid.html()), grid)
        for invalid in ('<table><tr><td rowspan="9999">A</td></tr></table>',
                        '<table><tr><td><script>x</script></td></tr></table>'):
            with self.assertRaises(ValueError):
                parse_table(invalid)

    def test_unverified_numeric_conflict_never_overwrites(self):
        bounds = (.1, .1, .8, .2)
        first = Block(1, bounds, "local", "text", "余额 1200.00", 0)
        cloud = Block(1, bounds, "cloud", "text", "余额 1700.00", 0, source="glm")
        page = PageView(1, [first], [Line(bounds, first.text, True)])
        output, decisions = merge_region(page, [first], [cloud], [], (0, 0, 1, 1))
        self.assertEqual(output, [first])
        self.assertEqual(decisions[0].state, "needs_review")

    def test_corroborated_local_field_survives_cloud_conflict(self):
        bounds = (.1, .1, .8, .2)
        first = Block(1,bounds,"local","text","余额 1200.00",0)
        cloud = Block(1,bounds,"cloud","text","余额 1700.00",0,source="glm")
        page = PageView(1,[first],[Line(bounds,first.text,True)])
        output,decisions = merge_region(page,[first],[cloud],[Line(bounds,first.text,True)],(0,0,1,1))
        self.assertEqual(output,[first])
        self.assertEqual(decisions[0].state,"keep_local")
        self.assertEqual(decisions[0].observations["retained_fields"][0]["local_value"],"1200.00")

    def test_numeric_conflict_requires_corroborating_original_reread(self):
        bounds = (.1, .1, .8, .2)
        first = Block(1, bounds, "local", "text", "余额 1200.00", 0)
        cloud = Block(1, bounds, "cloud", "text", "余额 1700.00", 0, source="glm")
        page = PageView(1, [first], [Line(bounds, first.text, True)])
        output, decisions = merge_region(page, [first], [cloud], [Line(bounds, cloud.text, True)], (0, 0, 1, 1))
        self.assertEqual(output, [cloud])
        self.assertEqual(decisions[0].state, "replace_region")

    def test_missing_text_supported_by_original_local_line(self):
        first = Block(1, (.1, .1, .8, .2), "local", "text", "合同", 0)
        missing = Block(1, (.1, .3, .8, .4), "cloud", "text", "签署完成", 1, source="glm")
        page = PageView(1, [first], [Line(first.bbox, first.text, True), Line(missing.bbox, missing.text, True)])
        resolved, choices = merge_region(page, [first], [missing], [Line(missing.bbox, missing.text, True)], (0, 0, 1, 1))
        self.assertEqual(resolved, [first, missing])
        self.assertTrue(any(choice.state == "add_region" for choice in choices))

    def test_pdf_render_without_context_manager_assumption(self):
        from hashlib import sha256
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "one.pdf"
            Image.new("RGB", (120, 80), "white").save(path, "PDF")
            with VisualSource(path, sha256(path.read_bytes()).hexdigest()) as source:
                self.assertEqual(source.page_count, 1)
                self.assertEqual(source.media(1, []), "scan")
                image = source.render(1)
                self.assertEqual(image.size[0] / image.size[1], 1.5)

    def test_table_rebuild_preserves_logical_row_identity(self):
        bounds = (.1, .2, .9, .5)
        grid = Grid(3, 3, tuple(GridCell(r, c, 1, 1, value) for r, row in enumerate(
            (("日期", "收入", "余额"), ("01", "10.00", "110.00"), ("02", "20.00", "130.00"))) for c, value in enumerate(row)))
        lines = []
        for r, row in enumerate(grid.row_values()):
            for c, value in enumerate(row):
                lines.append(Line((.1 + c * .2, .2 + r * .09, .25 + c * .2, .24 + r * .09), value, True))
        before = Block(1, bounds, "local", "text", grid.text(), 0)
        after = Block(1, bounds, "cloud", "table", grid.text(), 0, grid, "glm")
        page = PageView(1, [before], lines)
        output, choices = merge_region(page, [before], [after], lines, (0, 0, 1, 1))
        self.assertEqual(choices[0].state, "rebuild_table")
        self.assertEqual(output[0].grid.row_values(), grid.row_values())

    def test_complete_table_replaces_contained_small_blocks_without_duplicate(self):
        table_box = (.05, .1, .95, .9)
        values = (("日期", "收入", "余额"), ("01", "10.00", "110.00"), ("02", "20.00", "130.00"))
        grid = Grid(3, 3, tuple(GridCell(r, c, 1, 1, text) for r, row in enumerate(values) for c, text in enumerate(row)))
        blocks = []
        lines = []
        for r, row in enumerate(values):
            for c, text in enumerate(row):
                l, t = .1 + c * .25, .2 + r * .2
                bounds = (l, t, l + .05, t + .02)
                blocks.append(Block(1, bounds, f"local-{r}-{c}", "text", text, len(blocks)))
                lines.append(Line(bounds, text, True))
        cloud = Block(1, table_box, "cloud", "table", grid.text(), 0, grid, "glm")
        output, choices = merge_region(PageView(1, blocks, lines), blocks, [cloud], lines, (0, 0, 1, 1))
        self.assertEqual(output, [cloud])
        self.assertEqual(choices[0].state, "rebuild_table")

    def test_same_docling_node_has_distinct_physical_region_refs(self):
        record = {"document": {"pages": {"1": {"size": {"width": 100, "height": 100}}}, "texts": [
            {"self_ref": "#/texts/0", "text": "AB CD", "label": "text", "prov": [
                {"page_no": 1, "bbox": {"l": 10, "t": 10, "r": 30, "b": 20}, "charspan": [0, 2]},
                {"page_no": 1, "bbox": {"l": 40, "t": 10, "r": 60, "b": 20}, "charspan": [3, 5]}]}]}}
        blocks = local_pages(record, 1, ["raster_unknown"])[0].blocks
        self.assertEqual([block.text for block in blocks], ["AB", "CD"])
        self.assertEqual(len({block.ref for block in blocks}), 2)

    def test_physical_column_reassigns_balance_and_recovers_amount(self):
        from parsing.adapter.table_alignment import reconcile
        rows = (("Date","Amount","Balance"),("01/01/2024","900.00",""),("02/01/2024","100.00","1000.00"))
        grid = Grid(3,3,tuple(GridCell(r,c,1,1,value) for r,row in enumerate(rows) for c,value in enumerate(row)))
        cloud = Block(1,(.05,.1,.95,.65),"cloud","table",grid.text(),0,grid,"glm")
        observations = []
        actual = (rows[0],("01/01/2024","-100.00","900.00"),rows[2])
        for r,row in enumerate(actual):
            for c,value in enumerate(row):
                l,t = .1+c*.3,.15+r*.15
                observations.append(Line((l,t,l+.12,t+.035),value,True))
        result = reconcile(cloud,observations,observations)
        self.assertEqual(result.block.grid.row_values()[1],["01/01/2024","-100.00","900.00"])
        self.assertTrue(any(change["kind"]=="verified_column_move" for change in result.changes))

    def test_restore_missing_labeled_total_in_spanned_cell(self):
        from parsing.adapter.table_alignment import reconcile
        grid = Grid(2,2,(GridCell(0,0,1,1,"Item"),GridCell(0,1,1,1,"Amount"),GridCell(1,0,1,2,"Total Amt Payable:")))
        block = Block(1,(.1,.1,.9,.6),"cloud","table",grid.text(),0,grid,"glm")
        lines=[Line((.15,.15,.3,.2),"Item",True),Line((.6,.15,.8,.2),"Amount",True),
               Line((.15,.4,.8,.45),"Total Amt Payable: 6.35",True)]
        result=reconcile(block,lines,lines)
        self.assertEqual(result.block.grid.row_values()[1],["Total Amt Payable: 6.35"])

    def test_labeled_date_omitted_from_cloud_table_preserved(self):
        from parsing.adapter.merge import _retain_labeled_lines
        date = Line((.1,.1,.7,.15),"Receipt Date: 27/01/2018",True)
        first = Block(1,(.1,.1,.9,.8),"local","text",date.text+"\nItem 20.00",0)
        grid = Grid(1,2,(GridCell(0,0,1,1,"Item"),GridCell(0,1,1,1,"20.00")))
        cloud = Block(1,(.1,.2,.9,.8),"cloud","table",grid.text(),0,grid,"glm")
        result,records = _retain_labeled_lines([first],[cloud],PageView(1,[first],[date]),[date],(0,0,1,1))
        self.assertTrue(any("27/01/2018" in b.text for b in result))
        self.assertEqual(records[0]["bbox"],date.bbox)

    def test_split_date_label_and_value_are_retained_as_physical_row(self):
        from parsing.adapter.merge import _retain_labeled_lines
        label = Line((.4,.1,.5,.13),"Date:",True)
        date = Line((.51,.103,.7,.133),"13/03/2018",True)
        first = Block(1,(.1,.08,.9,.8),"local","text","Date: 13/03/2018\nItem 20.00",0)
        grid = Grid(1,2,(GridCell(0,0,1,1,"Item"),GridCell(0,1,1,1,"20.00")))
        cloud = Block(1,(.1,.2,.9,.8),"cloud","table",grid.text(),0,grid,"glm")
        result,records = _retain_labeled_lines([first],[cloud],PageView(1,[first],[label,date]),[label,date],(0,0,1,1))
        self.assertEqual(result[0].text,"Date: 13/03/2018")
        self.assertEqual(records[0]["bbox"],(.4,.1,.7,.133))

    def test_signed_amount_bank_balance_is_checkable(self):
        from parsing.adapter.quality import PageType
        values = (("Date","Amount","Balance"),("01/01/2024","100.00","1100.00"),
                  ("02/01/2024","-50.00","1050.00"),("03/01/2024","25.00","1075.00"))
        grid = Grid(4,3,tuple(GridCell(r,c,1,1,v) for r,row in enumerate(values) for c,v in enumerate(row)))
        table = Block(1,(.1,.1,.9,.9),"local","table",grid.text(),0,grid)
        page = PageView(1,[table],[],"native_text")
        issues = inspect(page,PageType("bank_statement","native_text",(),()),True)
        self.assertFalse(any(issue.rule.startswith("bank_balance") for issue in issues))

    def test_rotated_original_coordinates_round_trip(self):
        from parsing.adapter.hybrid import LocalRereader
        line=Line((.1,.2,.3,.4),"text",True)
        original=LocalRereader._map([line],(.2,.3,.8,.7),1)[0]
        expected=(.2+.6*.6,.3+.4*.1,.2+.6*.8,.3+.4*.3)
        for a,b in zip(original.bbox,expected,strict=True):self.assertAlmostEqual(a,b)

    def test_layout_order_preserves_every_reference_and_validates_columns(self):
        from parsing.adapter.layout_order import reorder_with_layout
        blocks=[Block(1,(x,y,x+.30,y+.06),f"local-{i}","text",f"Paragraph {i}",i)
                for i,(x,y) in enumerate(((.08,.2),(.58,.2),(.08,.4),(.58,.4),(.08,.6),(.58,.6)))]
        order=(0,2,4,1,3,5)
        cloud=[Block(1,blocks[i].bbox,f"cloud-{i}","text",blocks[i].text,j,source="glm") for j,i in enumerate(order)]
        result,evidence=reorder_with_layout(blocks,cloud)
        self.assertEqual([b.ref for b in result],[blocks[i].ref for i in order])
        self.assertEqual({b.ref for b in result},{b.ref for b in blocks})
        self.assertGreater(sum(evidence["previous_violations"]),sum(evidence["resolved_violations"]))

    def test_invalid_table_does_not_discard_valid_neighboring_text(self):
        crop=Crop(1,(0,0,1,1),b"","image/png",100,100)
        response={"data_info":{"num_pages":1,"pages":[{"width":100,"height":100}]},"layout_details":[[
            {"index":0,"label":"table","bbox_2d":[10,10,90,60],"width":100,"height":100,"content":"<table><tr><td rowspan='99'>X</td></tr></table>"},
            {"index":1,"label":"text","bbox_2d":[10,70,90,90],"width":100,"height":100,"content":"Title"}]]}
        invalid=[]
        blocks=response_blocks(response,crop,"test",invalid_blocks=invalid)
        self.assertEqual([b.text for b in blocks],["Title"])
        self.assertEqual(invalid[0]["bbox"],(.1,.1,.9,.6))
        with self.assertRaises(ValueError):response_blocks(response,crop,"test")

    def test_formula_normalization_preserves_operators(self):
        from parsing.adapter.hybrid_text import formula_signature
        self.assertEqual(formula_signature(r"$\left(x+1\right)$"),formula_signature("(x+1)"))
        self.assertNotEqual(formula_signature("x+1"),formula_signature("x-1"))

    def test_chinese_date_and_identifier_are_whole_protected_fields(self):
        from parsing.adapter.hybrid_text import labeled_values
        values=labeled_values("办理日期：2027年1月2日 档案编号：IND-SC-59000")
        self.assertEqual(values[0][2],"2027年1月2日")
        self.assertEqual(values[0][3],"date:2027-1-2")
        self.assertEqual(values[1][2],"IND-SC-59000")

    def test_independent_source_resolves_noncritical_ocr_variant_only(self):
        from parsing.adapter.quality import PageType
        bounds=(.1,.2,.8,.25)
        local=Block(1,bounds,"local","text","合同已确认",0)
        page=PageView(1,[local],[Line(bounds,"合同巳确认",True)])
        kind=PageType("legal_prose","scan",(),())
        initial=inspect(page,kind,True)
        self.assertTrue(any(i.status=="issue" for i in initial))
        verified=inspect(page,kind,True,independent=[Line(bounds,"合同已确认",True)])
        self.assertTrue(any(i.status=="resolved" for i in verified))
        self.assertFalse(any(i.status=="issue" for i in verified))
        page=PageView(1,[Block(1,bounds,"local","text","金额 1700.00",0)],[Line(bounds,"金额 1200.00",True)])
        self.assertTrue(any(i.status=="issue" for i in inspect(page,kind,True,independent=[Line(bounds,"金额 1700.00",True)])))

    def test_docling_list_marker_is_part_of_source_text(self):
        record={"document":{"pages":{"1":{"size":{"width":100,"height":100}}},"texts":[{
            "self_ref":"#/texts/0","label":"list_item","marker":"(1)","text":"原始正文","prov":[{
                "page_no":1,"bbox":{"l":10,"t":10,"r":90,"b":20},"charspan":[0,4]}]}]},
            "lines":{"1":[{"bbox":[.1,.1,.9,.2],"text":"(1) 原始正文","from_ocr":True}]}}
        page=local_pages(record,1,["scan"])[0]
        self.assertEqual(page.blocks[0].text,"(1) 原始正文")
        self.assertFalse(any(i.rule=="unmapped_ocr_line" for i in inspect(page,classify(page),True)))

    def test_verified_description_column_can_reject_spurious_ocr_digits(self):
        bounds=(.6,.4,.8,.45)
        grid=Grid(2,2,(GridCell(0,0,1,1,"数量"),GridCell(0,1,1,1,"状态"),GridCell(1,0,1,1,"3"),GridCell(1,1,1,1,"已登记")))
        table=Block(1,(.1,.2,.9,.6),"verified-table","table",grid.text(),0,grid)
        page=PageView(1,[table],[Line(bounds,"212",True)],"scan")
        kind=classify(page)
        issues=inspect(page,kind,True,corroboration=[Line(bounds,"已登记",True)],verified_tables={table.ref})
        self.assertFalse(any(issue.status=="issue" for issue in issues))
        self.assertTrue(any(issue.status=="resolved" for issue in issues))

    def test_noisy_png_uses_high_quality_jpeg_without_geometry_change(self):
        import numpy as np
        image=Image.fromarray(np.random.default_rng(7).integers(0,256,(550,650,3),dtype=np.uint8),"RGB")
        crop=crop_image(image,Region(1,(0,0,1,1),("scan",)))
        self.assertEqual(crop.mime,"image/jpeg")
        self.assertEqual((crop.width,crop.height),(650,550))
        self.assertEqual(crop.bbox,(0,0,1,1))
