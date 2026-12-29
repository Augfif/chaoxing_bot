import json
import os
import sys
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from xuexitong_mcp.client import URL_EXAMLIST, ChaoxingClient, parse_exam_rows

USERNAME = os.environ.get("CX_USERNAME")
PASSWORD = os.environ.get("CX_PASSWORD")
WXPUSHER_SPT = os.environ.get("WXPUSHER_SPT")
MY_SERVER_API = os.environ.get("MY_SERVER_API")
STOP_COURSE_NAME = os.environ.get("STOP_COURSE_NAME", "数据库系统原理")

HISTORY_FILE = Path("history.json")
BEIJING_TIME = timezone(timedelta(hours=8))
URGENT_WINDOW = timedelta(hours=8)
EXAM_GROUP = "学习通考试"


def load_history():
    if not HISTORY_FILE.exists():
        return {}
    return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))


def save_history(summary):
    temporary_file = HISTORY_FILE.with_suffix(".json.tmp")
    temporary_file.write_text(json.dumps(summary, ensure_ascii=False, indent=4), encoding="utf-8")
    temporary_file.replace(HISTORY_FILE)
    count = sum(len(tasks["作业"]) + len(tasks["考试"]) for tasks in summary.values())
    print(f"✅ 已将 {count} 项任务保存至 {HISTORY_FILE}")


# ===================== HTML 渲染 (看板样式) =====================
def build_html_message(tasks_summary):
    """使用卡片式看板样式渲染 HTML"""
    html = """
    <div style="background-color: #f4f5f7; padding: 15px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; color: #181d26;">
      <div style="font-size: 20px; font-weight: bold; margin-bottom: 15px; text-align: center;">学术任务看板</div>
    """

    has_tasks = False
    for course, tasks in tasks_summary.items():
        if not tasks["作业"] and not tasks["考试"]:
            continue

        has_tasks = True
        emoji = "💻" if any(kw in course for kw in ["数据", "算法", "计算", "编程", "程序", "软件", "系统"]) else "📚"

        html += f"""
        <div style="background: #ffffff; border: 1px solid #e0e2e6; border-radius: 12px; margin-bottom: 16px; overflow: hidden; box-shadow: 0 2px 6px rgba(0,0,0,0.05);">
            <div style="background-color: #f8fafc; padding: 12px 15px; font-size: 16px; font-weight: bold; border-bottom: 1px solid #e0e2e6; color: #1b61c9;">
                {emoji} {escape(course)}
            </div>
            <div style="padding: 15px;">
        """
        for ks in tasks["考试"]:
            html += f"""
            <div style="border: 1px dashed #b91c1c; border-radius: 8px; padding: 10px; margin-bottom: 10px; background-color: #fff5f5;">
                <div style="font-size: 14px; font-weight: bold; color: #b91c1c;">[考试] {escape(ks['title'])}</div>
                <div style="font-size: 12px; color: #b91c1c; margin-top: 4px;">状态：{escape(ks['time'])}</div>
            </div>
            """
        for zy in tasks["作业"]:
            html += f"""
            <div style="border: 1px dashed #16a34a; border-radius: 8px; padding: 10px; margin-bottom: 10px; background-color: #f0fdf4;">
                <div style="font-size: 14px; font-weight: bold; color: #16a34a;">[作业] {escape(zy['title'])}</div>
                <div style="font-size: 12px; color: #16a34a; margin-top: 4px;">状态：{escape(zy['time'])}</div>
            </div>
            """
        html += "</div></div>"

    html += "</div>"
    return html if has_tasks else None

# ===================== 推送逻辑 =====================
def push_to_server(tasks_summary):
    if not MY_SERVER_API:
        return False
    try:
        # 设置 timeout 为 5 秒，防止 GitHub Action 卡死
        res = requests.post(MY_SERVER_API, json=tasks_summary, timeout=5)
        if res.status_code == 200:
            print("✅ 成功推送到私人服务器接管")
            return True
        else:
            print(f"⚠️ 服务器返回异常状态码: {res.status_code}")
            return False
    except requests.exceptions.RequestException:
        print("❌ 无法连接私人服务器")
        return False

def push_to_wx(text):
    if not WXPUSHER_SPT:
        print("⚠️ 未配置 WxPusher SPT，跳过推送。")
        return False
    try:
        url = "https://wxpusher.zjiecode.com/api/send/message/simple-push"
        payload = {"content": text, "summary": "🚨 学习通任务截止提醒", "contentType": 2, "spt": WXPUSHER_SPT}
        res = requests.post(url, json=payload, timeout=10).json()
        if str(res.get("code")) == "0":
            print("✅ WxPusher 推送成功")
            return True
        else:
            print(f"❌ WxPusher 推送失败: {res.get('msg')}")
            return False
    except Exception as e:
        print(f"❌ 推送异常: {e}")
        return False

def collect_exams(client, now):
    response = client.get(URL_EXAMLIST)
    response.raise_for_status()
    page = BeautifulSoup(response.text, "html.parser")
    table = page.select_one("table.dataTable")
    if table is None:
        page_text = page.get_text(" ", strip=True)
        if any(label in page_text for label in ("暂无考试", "没有考试", "没有相关考试")):
            return []
        raise RuntimeError("考试列表结构异常，无法确认是否有待考任务")

    exam_rows = [
        [cell.get_text(" ", strip=True) for cell in row.find_all("td", recursive=False)]
        for row in table.select("tr.dataTr")
    ]
    exams = parse_exam_rows(exam_rows, now=now)
    if len(exams) != len(exam_rows):
        raise RuntimeError("考试列表中有无法识别的行，已停止更新")

    tasks = []
    for exam in exams:
        start = exam["start"].replace(tzinfo=BEIJING_TIME)
        end = exam["end"].replace(tzinfo=BEIJING_TIME)
        if end <= now or any(
            label in exam["status"] or label in exam["answer"]
            for label in ("已结束", "已过期", "已完成", "已提交", "待批阅")
        ):
            continue
        tasks.append({
            "title": exam["name"],
            "time": f"{start:%Y-%m-%d %H:%M} 至 {end:%Y-%m-%d %H:%M}",
            "start": start.isoformat(),
            "deadline": end.isoformat(),
        })
    return tasks


def collect_tasks(client, now):
    auth = client.ensure_login()
    if not auth.ok:
        raise RuntimeError("学习通登录失败，请检查账号、密码或是否需要人工验证")

    courses = {}
    for course in client.fetch_courses():
        name = course["name"]
        courses[name] = {"作业": [], "考试": []}
        if STOP_COURSE_NAME and STOP_COURSE_NAME in name:
            break
    if not courses:
        raise RuntimeError("课程列表返回 0 门课程，无法确认采集结果")

    failed_courses = []
    homework = client.fetch_deadline_overview(
        horizon_days=365, only_courses=set(courses), errors=failed_courses,
    )
    if set(courses).issubset(failed_courses):
        raise RuntimeError("所有监控课程的作业采集均失败")
    if failed_courses:
        print(f"⚠️ 有 {len(failed_courses)} 门课的作业未能读取，将保留这些课程的历史")

    for row in homework:
        if row["course"] in failed_courses:
            continue
        deadline = row["deadline_dt"]
        if deadline is not None:
            deadline = deadline.replace(tzinfo=BEIJING_TIME)
            if deadline <= now:
                continue
        courses[row["course"]]["作业"].append({
            "title": row["title"],
            "time": f"{deadline:%Y-%m-%d %H:%M} 截止" if deadline else "未获取到时间",
            "deadline": deadline.isoformat() if deadline else None,
        })

    exams = collect_exams(client, now)
    course_count = len(courses)
    if exams:
        courses.setdefault(EXAM_GROUP, {"作业": [], "考试": []})["考试"] = exams
    print(f"✅ 读取了 {course_count} 门课程，查到 {len(exams)} 场待考考试")
    return courses, failed_courses


def select_notifications(summary, history, now):
    notifications = {}
    for course, tasks in summary.items():
        previous_tasks = history.get(course, {})
        for kind, items in tasks.items():
            for item in items:
                target = item.get("start") or item["deadline"]
                if item.get("start") and datetime.fromisoformat(target) <= now:
                    target = item["deadline"]
                urgent = (
                    target is not None
                    and timedelta(0) <= datetime.fromisoformat(target) - now <= URGENT_WINDOW
                )
                previous = [task for task in previous_tasks.get(kind, []) if task["title"] == item["title"]]
                time_changed = item["deadline"] is not None and all(
                    task.get("deadline") is not None and task["time"] != item["time"]
                    for task in previous
                )
                if not previous or urgent or time_changed:
                    notifications.setdefault(course, {"作业": [], "考试": []})[kind].append(item)
    return notifications


def main():
    if not USERNAME or not PASSWORD:
        raise RuntimeError("请配置 CX_USERNAME 和 CX_PASSWORD")

    now = datetime.now(BEIJING_TIME)
    history = load_history()
    client = ChaoxingClient(phone=USERNAME, password=PASSWORD)
    summary, failed_courses = collect_tasks(client, now)
    notifications = select_notifications(summary, history, now)
    if notifications:
        if not push_to_server(notifications) and not push_to_wx(build_html_message(notifications)):
            raise RuntimeError("提醒发送失败，将保留上次历史以便重试")
    else:
        print("✅ 当前没有新增、变更或临近的任务")

    for course in failed_courses:
        if course in history:
            summary[course]["作业"] = history[course].get("作业", [])
    save_history(summary)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"❌ {error}", file=sys.stderr)
        sys.exit(1)
