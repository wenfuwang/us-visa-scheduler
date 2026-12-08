# -*- coding: utf-8 -*-
from datetime import date, datetime
from email.utils import formataddr
import json
import os
import random
import ssl
import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select, WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import time
import smtplib
from email.mime.text import MIMEText
from email.header import Header

# --- 全局配置 ---
# 所有个人设置都放在 config.json (已被 .gitignore 忽略，不会被提交)。
# 首次使用: 复制 config.example.json 为 config.json 并填写。
# 任何设置也可用环境变量覆盖，变量名为 VISA_<键名>，例如 VISA_EMAIL_PASSWORD。
CONFIG_FILE = os.environ.get("VISA_CONFIG_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"))

DEFAULTS = {
    "APPLICANT_NAME": "REPLACE_WITH_NAME_SHOWN_ON_SCHEDULE_PAGE",
    "LOCATION_NAME": "BEIJING",
    "BOOKING_ENABLED": False,
    "EARLIEST_DATE_STR": "today",        # 可接受的最早预约日期, "today" 表示运行当天
    "LATEST_DATE_STR": "2027-01-31",     # 可接受的最晚预约日期
    "DRY_RUN": True,                     # True=安全模式(不提交), False=真实预定
    "KEEP_BROWSER_OPEN_ON_EXIT": True,   # 任务完成后是否保持浏览器打开
    "SMTP_SERVER": "smtp.qq.com",
    "SMTP_PORT": 465,
    "EMAIL_SENDER": "",
    "EMAIL_PASSWORD": "",
    "EMAIL_RECEIVER": "",
}
PLACEHOLDER_NAME = DEFAULTS["APPLICANT_NAME"]


def _coerce(value, default):
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on")
    if isinstance(default, int):
        return int(value)
    return str(value)


def load_config():
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, encoding="utf-8") as f:
            user_cfg = json.load(f)
        unknown = set(user_cfg) - set(DEFAULTS)
        if unknown:
            print(f"警告: config.json 中有未知的键，将被忽略: {sorted(unknown)}")
        for k in DEFAULTS:
            if k in user_cfg:
                cfg[k] = _coerce(user_cfg[k], DEFAULTS[k])
    else:
        print(f"未找到配置文件 {CONFIG_FILE}，使用默认设置(仅监控，不预定)。")
    for k in DEFAULTS:
        env_val = os.environ.get(f"VISA_{k}")
        if env_val:
            cfg[k] = _coerce(env_val, DEFAULTS[k])
    return cfg


CONFIG = load_config()

# 领事馆: 按下拉框中显示的文字匹配 (英文或中文都可)，不依赖内部 ID。
LOCATION_NAME = CONFIG["LOCATION_NAME"].upper()
LOCATION_ALIASES = {
    "BEIJING": ["BEIJING", "北京"],
    "SHANGHAI": ["SHANGHAI", "上海"],
    "GUANGZHOU": ["GUANGZHOU", "广州"],
    "WUHAN": ["WUHAN", "武汉"],
    "SHENYANG": ["SHENYANG", "沈阳"],
}
LOCATION_MATCHES = LOCATION_ALIASES.get(LOCATION_NAME, [LOCATION_NAME])

# --- 自动预定配置 ---
BOOKING_CONFIG = {
    "BOOKING_ENABLED": CONFIG["BOOKING_ENABLED"],
    "EARLIEST_DATE_STR": date.today().isoformat() if CONFIG["EARLIEST_DATE_STR"].lower() == "today" else CONFIG["EARLIEST_DATE_STR"],
    "LATEST_DATE_STR": CONFIG["LATEST_DATE_STR"],
    "DRY_RUN": CONFIG["DRY_RUN"],
    "KEEP_BROWSER_OPEN_ON_EXIT": CONFIG["KEEP_BROWSER_OPEN_ON_EXIT"],
}

# 邮件配置 (在 config.json 或环境变量中设置，不要写在代码里)
SMTP_SERVER = CONFIG["SMTP_SERVER"]
SMTP_PORT = CONFIG["SMTP_PORT"]
EMAIL_SENDER = CONFIG["EMAIL_SENDER"]
EMAIL_PASSWORD = CONFIG["EMAIL_PASSWORD"]
EMAIL_RECEIVER = CONFIG["EMAIL_RECEIVER"]
EMAIL_ENABLED = bool(EMAIL_SENDER and EMAIL_PASSWORD and EMAIL_RECEIVER)

# --- 邮件发送函数 ---
def send_notification_email(added_dates, removed_dates, all_dates):
    if not added_dates and not removed_dates: return
    subject = f"【签证监控】{LOCATION_NAME} F1签证日期变动！"
    body_lines = [f"领事馆: {LOCATION_NAME}"]
    if added_dates:
        body_lines.append("\n新增的可预约日期:")
        for d in sorted(added_dates): body_lines.append(f"  ✅ {d}")
    if removed_dates:
        body_lines.append("\n不再可用的日期:")
        for d in sorted(removed_dates): body_lines.append(f"  ❌ {d}")
    body_lines.append("\n\n当前所有可预约日期:")
    body_lines.append("\n".join([f"  - {d}" for d in sorted(all_dates)]) if all_dates else "  (暂无可用日期)")
    _send_email(subject, "\n".join(body_lines))

def send_booking_confirmation_email(booked_date, booked_time):
    mode = "模拟" if BOOKING_CONFIG['DRY_RUN'] else "成功"
    subject = f"【签证预定{mode}】{LOCATION_NAME} F1签证已{mode}预定！"
    body = (
        f"领事馆: {LOCATION_NAME}\n"
        f"预定状态: {mode.upper()}\n\n"
        f"已为您自动选择并{mode}提交了以下时间：\n"
        f"  📅 日期: {booked_date}\n"
        f"  🕒 时间: {booked_time}\n\n"
    )
    if BOOKING_CONFIG['DRY_RUN']:
        body += "注意：当前为安全模式(Dry Run)，未点击最终提交按钮。\n"
    else:
        body += "请立即登录官方网站确认预定结果！\n"
    if BOOKING_CONFIG['KEEP_BROWSER_OPEN_ON_EXIT']:
        body += "\n脚本已执行完毕，浏览器保持打开状态供您检查。"
    _send_email(subject, body)

def _send_email(subject, body):
    if not EMAIL_ENABLED:
        print(f"(未配置邮箱，跳过邮件) {subject}")
        return
    try:
        msg = MIMEText(body, "plain", "utf-8")
        msg["From"] = formataddr((f"{LOCATION_NAME}签证监控", EMAIL_SENDER))
        msg["To"] = EMAIL_RECEIVER
        msg["Subject"] = Header(subject, 'utf-8')
        print("正在连接邮件服务器...")
        context = ssl.create_default_context()  # 校验服务器证书，防止密码被中间人截获
        with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, context=context, timeout=30) as server:
            server.login(EMAIL_SENDER, EMAIL_PASSWORD)
            print("邮件服务器登录成功，正在发送邮件...")
            server.sendmail(EMAIL_SENDER, [EMAIL_RECEIVER], msg.as_string())
        print(f"邮件已成功发送至 {EMAIL_RECEIVER}")
    except Exception as e:
        print(f"邮件发送失败，错误: {e}")

def countdown_timer(total_seconds):
    """在终端显示倒计时，单行刷新直到结束。"""
    print()
    while total_seconds > 0:
        mins, secs = divmod(total_seconds, 60)
        print(f'下一次检查将在 {mins:02d}:{secs:02d} 后开始...', end='\r')
        time.sleep(1)
        total_seconds -= 1
    print("\n倒计时结束。                                   ")

# --- 主程序 ---
def check_config():
    if CONFIG["APPLICANT_NAME"] == PLACEHOLDER_NAME or not CONFIG["APPLICANT_NAME"].strip():
        raise SystemExit(
            "请先在 config.json 中把 APPLICANT_NAME 改成预约页面上显示的申请人姓名 "
            "(与页面上的文字完全一致)。Set APPLICANT_NAME in config.json to the name shown on the schedule page."
        )
    for k in ("EARLIEST_DATE_STR", "LATEST_DATE_STR"):
        datetime.strptime(BOOKING_CONFIG[k], "%Y-%m-%d")
    print(f"领事馆: {LOCATION_NAME} | 日期范围: {BOOKING_CONFIG['EARLIEST_DATE_STR']} 至 {BOOKING_CONFIG['LATEST_DATE_STR']}")
    print(f"自动预定: {'开启' if BOOKING_CONFIG['BOOKING_ENABLED'] else '关闭(仅监控)'} | DRY_RUN: {BOOKING_CONFIG['DRY_RUN']}")
    if not EMAIL_ENABLED:
        print("提示: 邮箱未配置完整，日期变动只会打印在终端，不会发邮件。")


def find_location_value(driver):
    """在领事馆下拉框中按显示文字找到目标领事馆，返回其 value；找不到时返回 None。"""
    select = Select(driver.find_element(By.ID, "post_select"))
    for opt in select.options:
        text = (opt.text or "").strip().upper()
        if opt.get_attribute("value") and any(m.upper() in text for m in LOCATION_MATCHES):
            return opt.get_attribute("value")
    return None


def main():
    check_config()
    options = uc.ChromeOptions()
    options.add_argument("--no-first-run")
    options.add_argument("--no-service-autorun")
    driver = uc.Chrome(options=options)
    
    booking_completed_successfully = False

    try:
        wait = WebDriverWait(driver, 60)
        current_dates = set()
        
        # 动态等待配置
        SHORT_WAIT_MIN, SHORT_WAIT_MAX = 3, 5
        LONG_REST_MIN, LONG_REST_MAX = 7, 9
        CHECKS_BEFORE_LONG_REST = random.randint(4, 7)
        check_counter = 0

        # 1. 手动登录
        driver.get("https://www.usvisascheduling.com/zh-CN/schedule/")
        print("="*50)
        print("页面已打开，请在浏览器中手动完成登录和二次验证。")
        print("重要提示：请确保您当前操作的申请是您的 F1 签证申请！")
        if BOOKING_CONFIG['BOOKING_ENABLED']:
            print("\n--- 自动预定已启用 ---")
            print(f"可接受日期范围: {BOOKING_CONFIG['EARLIEST_DATE_STR']} 至 {BOOKING_CONFIG['LATEST_DATE_STR']}")
            print(f"模式: {'安全模式 (Dry Run)' if BOOKING_CONFIG['DRY_RUN'] else '真实预定模式'}")
            print(f"结束时保持浏览器: {'是' if BOOKING_CONFIG['KEEP_BROWSER_OPEN_ON_EXIT'] else '否'}")
            print("------------------------")
        input("登录和验证完成后，请按 Enter 键继续运行脚本...")
        print("="*50)

        # 2. 循环监控
        while True:
            try:
                print(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] 开始新一轮检查...")
                driver.refresh()
                print("页面已刷新，等待页面加载...")

                # 等待并选择领事馆
                # 申请人姓名来自 config.json 的 APPLICANT_NAME
                name = CONFIG['APPLICANT_NAME'].strip()
                name_literal = f"'{name}'" if '"' in name else f'"{name}"'
                name_xpath = f"//label[normalize-space(text())={name_literal}]"
                wait.until(EC.visibility_of_element_located((By.XPATH, name_xpath)))
                print("申请人加载成功，等待领事馆选择下拉框及其选项加载...")

                print("正在等待目标领事馆选项加载...")
                location_value = wait.until(find_location_value)
                print("目标领事馆选项已成功加载。")

                select = Select(driver.find_element(By.ID, "post_select"))
                print(f"正在选择领事馆: {LOCATION_NAME}")
                select.select_by_value(location_value)
                
                print("领事馆选择成功，等待日历加载...")
                wait.until(EC.text_to_be_present_in_element((By.ID, "datepicker-message"), "选择日期"))
                print("日历加载完成！")

                available_dates = set()
                day_cells = driver.find_elements(By.CSS_SELECTOR, "td[data-handler='selectDay'].greenday")
                for cell in day_cells:
                    try:
                        day = cell.find_element(By.CSS_SELECTOR, "a.ui-state-default").text
                        month = int(cell.get_attribute("data-month")) + 1
                        year = int(cell.get_attribute("data-year"))
                        available_dates.add(date(year, month, int(day)).isoformat())
                    except Exception as e:
                        print(f"解析日期单元格时出错: {e}")

                if available_dates != current_dates:
                    print("---!!! 日期有变动 !!! ---")
                    added = available_dates - current_dates
                    removed = current_dates - available_dates
                    send_notification_email(added, removed, available_dates)
                    current_dates = available_dates
                else:
                    print(f"日期无变化。当前可用: {sorted(list(current_dates)) if current_dates else '无'}")

                # --- 自动预定逻辑 ---
                if BOOKING_CONFIG["BOOKING_ENABLED"] and current_dates:
                    earliest_date = datetime.strptime(BOOKING_CONFIG["EARLIEST_DATE_STR"], "%Y-%m-%d").date()
                    latest_date = datetime.strptime(BOOKING_CONFIG["LATEST_DATE_STR"], "%Y-%m-%d").date()

                    potential_dates = sorted([
                        d for d in current_dates 
                        if earliest_date <= datetime.strptime(d, "%Y-%m-%d").date() <= latest_date
                    ])
                    
                    if not potential_dates:
                        print(f"有可用日期，但不在设定的 {earliest_date} 到 {latest_date} 范围内，不进行预定。")
                    else:
                        book_date_str = potential_dates[0]
                        book_date_obj = datetime.strptime(book_date_str, "%Y-%m-%d").date()
                        print(f"---!!! 发现符合条件的目标日期: {book_date_str} !!!---")
                        print("开始执行自动预定流程...")

                        day_to_click = str(book_date_obj.day)
                        month_to_click = str(book_date_obj.month - 1)
                        year_to_click = str(book_date_obj.year)
                        
                        # 使用更精确的XPath定位器，它同时匹配年、月、日
                        target_cell_xpath = f"//td[@data-year='{year_to_click}' and @data-month='{month_to_click}']//a[text()='{day_to_click}']"
                        target_cell_link = wait.until(EC.element_to_be_clickable((By.XPATH, target_cell_xpath)))
                        print(f"步骤 1/4: 正在点击日期 {book_date_str}...")
                        target_cell_link.click()

                        print("步骤 2/4: 等待并选择时间...")
                        # 找到第一个radio按钮并点击
                        first_time_radio = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, "#time_select input[name='schedule-entries']")))
                        booked_time = first_time_radio.find_element(By.XPATH, "..").text.strip()
                        print(f"选择最早时间点: {booked_time}")
                        first_time_radio.click()

                        print("步骤 3/4: 等待提交按钮...")
                        submit_button = wait.until(EC.element_to_be_clickable((By.ID, "submitbtn")))

                        print("步骤 4/4: 执行提交...")
                        if not BOOKING_CONFIG["DRY_RUN"]:
                            print("真实模式：正在点击提交按钮！")
                            submit_button.click()
                            print("--- 预定已提交！---")
                        else:
                            print("安全模式 (Dry Run)：跳过最终提交步骤。")
                            print("--- 模拟预定完成 ---")
                        
                        send_booking_confirmation_email(book_date_str, booked_time)
                        print("预定流程执行完毕，已跳出监控循环。")
                        booking_completed_successfully = True
                        break

                check_counter += 1
                if not booking_completed_successfully:
                    print(f"\n--- 本轮检查完成 (第 {check_counter} 次) ---")
                    if check_counter % CHECKS_BEFORE_LONG_REST == 0:
                        rest_minutes = random.randint(LONG_REST_MIN, LONG_REST_MAX)
                        print(f"长时间休眠 {rest_minutes} 分钟...")
                        countdown_timer(rest_minutes * 60)
                        CHECKS_BEFORE_LONG_REST = random.randint(4, 7)
                        check_counter = 0
                    else:
                        wait_minutes = random.randint(SHORT_WAIT_MIN, SHORT_WAIT_MAX)
                        print(f"常规等待 {wait_minutes} 分钟...")
                        countdown_timer(wait_minutes * 60)

            except Exception as e:
                print(f"本轮检查出现错误: {e}")
                print("将等待1分钟后重试。")
                countdown_timer(60)
        
        if booking_completed_successfully:
            print("\n" + "="*50)
            print("脚本已完成预定任务。")
            if BOOKING_CONFIG.get("KEEP_BROWSER_OPEN_ON_EXIT", False):
                print("浏览器将保持打开状态供您检查。")
                input("您可以随时按 Enter 键来关闭浏览器并终止程序...")
            else:
                print("任务完成，根据配置将自动关闭浏览器。")

    finally:
        print("\n程序即将终止，正在关闭浏览器...")
        driver.quit()

if __name__ == "__main__":
    main()