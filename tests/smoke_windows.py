"""在独立临时目录验证工作台、草稿保护、成片导出和历史下载。"""

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory


def check_workspace(root, temp):
    from PIL import Image
    from streamlit.testing.v1 import AppTest

    import media
    import planner
    import workflow
    from storage import ASSETS, DATA, digest, read, write

    app = AppTest.from_file(str(root / "studio.py"), default_timeout=20).run()
    assert not app.exception, [item.message for item in app.exception]
    assert not app.error, [item.value for item in app.error]
    assert any(button.label == "添加镜头" for button in app.button)

    if media.FONTS:
        app.session_state["sub_enabled"] = True
        app.session_state["subtitle_sample"] = True
        app.run()
        sample = next(item for item in app.expander if item.label == "字幕效果预览")
        assert not app.exception and not sample.warning
        assert any("data:image/webp;base64," in item.value for item in sample.get("html"))
        app.session_state["subtitle_sample"] = False
        app.run()

    def click(label):
        next(b for b in app.button if b.label == label).click().run()
        assert not app.exception, [item.message for item in app.exception]

    # 用页面实际保存的草稿做回归，确认坏记录不会覆盖仍在编辑的第二镜。
    click("添加镜头")
    click("保存草稿")
    draft_file = DATA / "draft.json"
    draft = read(draft_file)
    click("添加镜头")
    ids = [row["id"] for row in app.session_state["scenes"]]
    assert len(ids) == 2
    for change in ({"transition_duration": "坏数据"}, {"audio": {"volume": -1}}):
        write(draft_file, {**draft, **change})
        click("恢复上次保存的草稿")
        assert app.error
        assert [row["id"] for row in app.session_state["scenes"]] == ids
    write(draft_file, draft)
    click("恢复上次保存的草稿")
    assert not app.error and len(app.session_state["scenes"]) == 1

    ASSETS.mkdir(parents=True, exist_ok=True)
    colors = {"first.png": "#335577", "second.png": "#993355"}
    for filename, color in colors.items():
        Image.new("RGB", (320, 180), color).save(ASSETS / filename)

    cfg = {
        **draft,
        "scenes": [dict(planner.shot(seconds=1), media=name) for name in colors],
        "folder": str(temp / "导出"),
        "ratio": "16:9",
        "resolution": "480p",
        "codec": "H.264",
        "transition": "交叉淡化",
        "audio": {"mode": "无配音"},
        "captions": {"enabled": False},
    }
    plan = workflow.prepare(cfg, "")
    assert plan["actions"] == ["本地", "本地"]
    with ThreadPoolExecutor(max_workers=1) as executor:
        task = workflow.new_task(cfg, plan, "", executor)

    status = read(task / "status.json")
    assert status["stage"] == "已完成", status
    exported = Path(status["output"])
    assert exported.is_file() and digest(exported) == digest(task / "final.mp4")
    assert abs(media.inspect(exported, "video") - 2) < 0.05
    workflow.validate_video(exported)
    # 损坏的审片结果不能影响已生成的视频下载。
    write(task / "review.json", [{"shot": 99, "prompt": "测试", "problem": "无效镜号"}])
    app.run()
    click("查看结果")
    assert any("成片仍可下载" in warning.value for warning in app.warning)
    assert any(b.label == "下载成片" for b in app.get("download_button"))
    print("工作台启动、草稿恢复、转场、两秒 H.264 导出和历史下载检查通过。")


def main():
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    sys.path.insert(0, str(root))
    with TemporaryDirectory(prefix="nivo-smoke-") as folder:
        temp = Path(folder)
        os.environ["VIDEO_AGENT_DATA"] = str(temp / "data")
        check_workspace(root, temp)


if __name__ == "__main__":
    main()
