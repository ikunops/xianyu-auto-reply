"""
闲鱼商品自动发布器

功能：
1. 使用 Playwright 无头浏览器自动化操作闲鱼发布页面
2. 支持上传图片、填写标题描述、设置价格等
3. 支持浏览器复用（批量发布时减少启动次数）
4. 支持反检测（隐藏 webdriver 标识）

迁移自旧项目 utils/xianyu_publisher.py，适配新框架异步架构
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
from pathlib import Path
from typing import Optional

from loguru import logger
from playwright.async_api import Browser, BrowserContext, Page, async_playwright
from common.utils.browser_utils import ensure_playwright_browser_path, get_chromium_executable_path
from common.services.publish_image_service import cleanup_temp_images, download_remote_image


class XianyuPublisher:
    """闲鱼商品发布器
    
    使用 Playwright 控制浏览器完成商品发布流程：
    1. 访问发布页面（需要 Cookie 已注入）
    2. 上传商品图片
    3. 填写标题和描述
    4. 等待分类自动识别，选择分类
    5. 输入价格
    6. 设置包邮
    7. 点击发布，等待跳转到商品详情页
    """

    def __init__(self, static_root: str | Path | None = None):
        self.browser: Optional[Browser] = None
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self.playwright = None
        self.is_initialized = False
        self.current_cookie: Optional[str] = None
        self.temp_image_paths: list[str] = []
        self.static_root = Path(static_root) if static_root else None
        # 运行时类目黑名单：发布被拦（网页版不支持）的类目累计进来，后续发布与重选时跳过。
        # 推荐类目列表随标题变，静态名单 BLOCKED_CATEGORIES 覆盖不全（2026-11-24 AI实操课被拦）。
        self._blocked_categories: set[str] = set()

    async def _resolve_upload_image_path(self, image_path: str) -> str:
        if re.match(r"^https?://", image_path, re.IGNORECASE):
            file_path = await download_remote_image(image_path)
            self.temp_image_paths.append(file_path)
            return file_path

        if image_path.startswith("/static/") or image_path.startswith("static/"):
            relative_path = image_path.lstrip("/").replace("static/", "", 1)
            if self.static_root:
                return str(self.static_root / relative_path)
            return os.path.abspath(image_path.lstrip("/"))

        if image_path.startswith("/"):
            return image_path

        return os.path.abspath(image_path)

    def _cleanup_temp_images(self):
        if not self.temp_image_paths:
            return
        cleanup_temp_images(self.temp_image_paths)
        self.temp_image_paths = []

    async def initialize(self, headless: bool = True, force_reinit: bool = False):
        """初始化浏览器（增强反检测）
        
        Args:
            headless: 是否使用无头模式
            force_reinit: 是否强制重新初始化（即使已经初始化）
        """
        if self.is_initialized and not force_reinit:
            logger.info("✅ 浏览器已初始化，复用现有实例")
            return

        # Docker环境下强制无头模式（容器内无显示器，有头模式会报错）
        if not headless and os.environ.get("BROWSER_HEADLESS", "").lower() == "true":
            logger.info("检测到BROWSER_HEADLESS=true，强制使用无头模式")
            headless = True

        if self.is_initialized and force_reinit:
            await self.close_only_browser()

        ensure_playwright_browser_path()
        self.playwright = await async_playwright().start()

        browser_args = [
            "--disable-blink-features=AutomationControlled",
            "--disable-dev-shm-usage",
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-web-security",
            "--disable-features=IsolateOrigins,site-per-process",
            "--window-size=1920,1080",
            "--start-maximized",
        ]

        chromium_path = get_chromium_executable_path()

        launch_kwargs = dict(
            headless=headless,
            args=browser_args,
            ignore_default_args=["--enable-automation"],
        )
        if chromium_path:
            launch_kwargs["executable_path"] = chromium_path

        self.browser = await self.playwright.chromium.launch(**launch_kwargs)

        self.context = await self.browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            permissions=["geolocation", "notifications"],
            java_script_enabled=True,
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
        )

        self.page = await self.context.new_page()

        # 注入 JS 隐藏自动化标识
        await self.page.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
            Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN', 'zh', 'en'] });
            window.chrome = { runtime: {} };
        """)

        self.page.set_default_timeout(30000)
        self.page.set_default_navigation_timeout(60000)
        self.is_initialized = True

        logger.info("✅ 浏览器初始化成功（已启用反检测）")

    async def set_cookies(self, cookies_str: str):
        """向浏览器注入闲鱼登录 Cookie
        
        Args:
            cookies_str: Cookie 字符串，格式为 key=value; key2=value2
        """
        if not self.context:
            raise Exception("浏览器未初始化，请先调用 initialize()")

        cookie_list = []
        for item in cookies_str.split(";"):
            item = item.strip()
            if "=" in item:
                name, value = item.split("=", 1)
                for domain in [".goofish.com", ".taobao.com", ".alipay.com"]:
                    cookie_list.append({
                        "name": name.strip(),
                        "value": value.strip(),
                        "domain": domain,
                        "path": "/",
                        "httpOnly": True,
                        "secure": True,
                        "sameSite": "Lax",
                    })

        await self.context.add_cookies(cookie_list)
        self.current_cookie = cookies_str
        logger.info(f"✅ 已注入 {len(cookie_list)} 个 Cookie（覆盖多个域名）")

    async def reinitialize_page(self):
        """复用浏览器实例，只重新创建页面（用于批量发布场景）"""
        if not self.is_initialized or not self.context:
            raise Exception("浏览器未初始化")

        if self.page:
            await self.page.close()

        self.page = await self.context.new_page()
        self.page.set_default_timeout(30000)
        self.page.set_default_navigation_timeout(60000)
        logger.info("✅ 页面已重新创建（浏览器复用）")

    async def publish_item(
        self,
        item_data: dict,
        cookie_data: dict,
        reuse_browser: bool = False,
        should_close: bool = True,
        on_stage=None,
    ) -> dict:
        """发布商品到闲鱼（按原项目完整流程迁回）

        on_stage: 可选异步回调 async def(name: str)，用于上报当前流程阶段。
        """
        result = {
            "success": False,
            "message": "",
            "item_url": None,
            "item_id": None,
            "screenshot": None,
        }

        async def _stage(name: str) -> None:
            if on_stage is None:
                return
            try:
                await on_stage(name)
            except Exception:  # 阶段上报绝不能影响发布本身
                pass

        try:
            logger.info("=" * 80)
            logger.info("📝 开始发布商品")
            logger.info("=" * 80)
            logger.info(f"商品信息: {item_data.get('description', '')[:50]}...")
            logger.info(f"浏览器复用模式: {reuse_browser}")
            await _stage("prepare")

            headless = True
            logger.info("🖥️ 使用无头模式（浏览器不可见）")

            if reuse_browser and self.is_initialized and self.current_cookie == cookie_data["cookie"]:
                logger.info("🔄 复用现有浏览器，重新创建页面...")
                await self.reinitialize_page()
            else:
                await self.initialize(headless=headless)

            if not (reuse_browser and self.is_initialized and self.current_cookie == cookie_data["cookie"]):
                await self.set_cookies(cookie_data["cookie"])

            logger.info("\n[步骤1] 🌐 先访问闲鱼首页，触发Cookie初始化...")
            await self.page.goto("https://www.goofish.com", wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(1)

            logger.info("\n[步骤2] 🌐 访问登录页面...")
            await self.page.goto(
                "https://login.taobao.com/member/login.jhtml",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            await asyncio.sleep(1)

            publish_url = "https://www.goofish.com/publish?spm=a21ybx.item.sidebar.1.297e3da6aDZAmV"
            logger.info(f"\n[步骤3] 🌐 访问发布页面: {publish_url}")
            await self.page.goto(publish_url, wait_until="domcontentloaded", timeout=60000)
            await asyncio.sleep(3)

            current_url = self.page.url
            logger.info("✅ 页面已加载")
            logger.info(f"当前URL: {current_url}")

            if "login" in current_url or "auth" in current_url:
                raise Exception("Cookie已失效，页面跳转到登录页")

            page_title = await self.page.title()
            logger.info(f"页面标题: {page_title}")

            page_text = await self.page.evaluate("() => document.body.innerText")

            # 登录态检测（2026-10-23 修复）：
            # 旧条件 `"立即登录" in text and "扫码登录" not in text` 会被登录弹窗自带的
            # 「扫码登录」四个字绕过，未登录也判为正常，后续点击全部撞在弹窗上超时。
            # 改为：二维码弹窗可见 / 出现「立即登录」/ 缺少发布表单，任一命中即判失效。
            qr_visible = False
            try:
                qr_visible = bool(await self.page.evaluate("""() => {
                  const m = document.querySelector('.ant-modal-wrap, [class*="qr-modal"]');
                  if (!m) return false;
                  const cs = getComputedStyle(m);
                  if (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0') return false;
                  const r = m.getBoundingClientRect();
                  if (r.width < 40 || r.height < 40) return false;
                  const t = (m.innerText || '');
                  // 登录二维码弹窗特征：出现扫码/登录字样
                  return /扫码|二维码|登录/.test(t) || t.trim() === '';
                }"""))
            except Exception:
                qr_visible = False

            has_form = ("添加首图" in page_text) or ("宝贝图片" in page_text)
            not_logged_in = (
                qr_visible
                or "登录后可以" in page_text
                or "立即登录" in page_text
            )

            if not_logged_in and not has_form:
                logger.error(
                    f"Cookie已失效：qr_modal={qr_visible}, "
                    f"has_form={has_form}, text={page_text[:120]!r}"
                )
                raise Exception("Cookie已失效，页面未登录（需要重新扫码）")

            if not has_form:
                logger.info("⏳ 等待React渲染发布页面...")
                await asyncio.sleep(5)
                page_text = await self.page.evaluate("() => document.body.innerText")

                if "添加首图" not in page_text and "宝贝图片" not in page_text:
                    logger.error("页面可能不是发布页面，或者Cookie无效")
                    logger.error(f"页面内容: {page_text[:500]}")
                    raise Exception("页面可能不是发布页面，或者Cookie无效")

            screenshot = await self.page.screenshot(full_page=True)
            result["screenshot"] = base64.b64encode(screenshot).decode()

            logger.info("✅ 登录状态正常")
            logger.info("\n⏳ 等待React应用渲染表单元素...")
            try:
                initial_inputs = await self.page.query_selector_all("input")
                logger.info(f"   初始状态: 找到 {len(initial_inputs)} 个input元素")

                if len(initial_inputs) == 0:
                    logger.info("   React应用可能还在渲染，等待表单元素出现...")
                    await self.page.wait_for_selector("input, button, textarea", timeout=30000)
                    logger.info("   ✅ 表单元素已渲染")
                else:
                    logger.info("   ✅ 表单元素已存在")

                all_inputs = await self.page.query_selector_all("input")
                all_buttons = await self.page.query_selector_all("button")
                all_textareas = await self.page.query_selector_all("textarea")
                logger.info(
                    f"   验证结果: {len(all_inputs)} 个input, {len(all_buttons)} 个button, {len(all_textareas)} 个textarea"
                )

            except Exception as e:
                logger.warning(f"   方法1失败，尝试方法2: {e}")
                await self.page.wait_for_function(
                    """
                    () => {
                        const inputs = document.querySelectorAll('input, button, textarea');
                        return inputs.length > 0;
                    }
                    """,
                    timeout=30000,
                )
                logger.info("   ✅ 表单元素已渲染（通过JavaScript）")

                all_inputs = await self.page.query_selector_all("input")
                all_buttons = await self.page.query_selector_all("button")
                all_textareas = await self.page.query_selector_all("textarea")
                logger.info(
                    f"   验证结果: {len(all_inputs)} 个input, {len(all_buttons)} 个button, {len(all_textareas)} 个textarea"
                )

            logger.info("✅ React应用渲染完成")

            captcha_selectors = [".nc-container", "#nc_1_n1z", ".captcha-container"]
            has_captcha = False
            for selector in captcha_selectors:
                captcha = await self.page.query_selector(selector)
                if captcha:
                    logger.warning(f"\n⚠️ 检测到滑块验证: {selector}")
                    logger.warning("需要通过滑块验证才能继续")
                    has_captcha = True
                    break

            if has_captcha:
                logger.warning("提示：可以集成滑块验证工具来自动处理")

            logger.info("\n[步骤2] 📷 上传商品图片...")
            images = item_data.get("images", [])
            if not images:
                raise Exception("❌ 未提供商品图片，无法发布")

            logger.info(f"共有 {len(images)} 张图片需要上传")
            await self._upload_images(images)

            logger.info("\n[步骤3] ⏳ 等待图片上传和分类自动识别...")
            await asyncio.sleep(5)

            try:
                category_elements = await self.page.query_selector_all('[class*="category"], [class*="分类"]')
                if category_elements:
                    logger.info(f"✅ 检测到 {len(category_elements)} 个分类相关元素")
            except Exception:
                pass

            logger.info("\n[步骤4] 📝 填写宝贝描述...")
            await _stage("content")
            await self._fill_description(item_data)

            logger.info("\n[步骤5] ⏳ 等待分类自动变化...")
            await asyncio.sleep(3)

            await _stage("category")
            await self._select_category()

            # 规格/库存模式开关：默认关闭。
            # 背景：闲鱼发布页无独立库存框，库存挂在「商品规格」里；但平台要求每个规格
            # 至少 2 个规格值，而多规格订单会带 spec_value，现有卡券(is_multi_spec=false)
            # 在有规格信息时不会被匹配 → 会破坏自动发货。故默认跳过规格，库存按平台默认；
            # 待卡券侧按规格配置完成后再开启：环境变量 XIANYU_SPEC_MODE=1
            import os as _os
            if _os.environ.get('XIANYU_SPEC_MODE', '0') == '1':
                await self._fill_spec_and_stock(item_data)
            else:
                logger.info("\n[步骤7] ⏭️ 跳过商品规格（库存按平台默认值；如需规格库存请设 XIANYU_SPEC_MODE=1）")
            await asyncio.sleep(1)

            await _stage("fields")
            await self._fill_price(item_data)

            await self._fill_stock(int(item_data.get('stock') or 9999))

            logger.info("\n[步骤10] ⏭️ 跳过服务选择...")
            await asyncio.sleep(1)
            logger.info("\n[步骤11] ⏭️ 跳过服务选择...")
            await asyncio.sleep(1)
            logger.info("\n[步骤11] ⏭️ 跳过服务选择...")
            await asyncio.sleep(1)

            await self._set_free_shipping()

            await _stage("address")
            await self._set_item_address(item_data)

            await _stage("submit")
            # 2026-11-28：发布被拦（类目受限）不再直接判失败——把当前类目记入
            # 运行时黑名单、重选类目后再点发布，最多 3 次。此前 AI 类标题推荐
            # 类目全是受限类目时，一次被拦整条报废。
            for _pub_attempt in range(1, 4):
                result.pop("failure_reason", None)
                await self._click_publish_button(result)
                if result.get("success") or result.get("failure_reason") != "category_blocked_on_web":
                    break
                _blocked_cat = await self._get_selected_category_text()
                if _blocked_cat:
                    self._blocked_categories.add(_blocked_cat)
                logger.warning(
                    f"⚠️ 发布被拦（第{_pub_attempt}/3次）：类目「{_blocked_cat or '未知'}」已记入黑名单，重选类目后重试"
                )
                await asyncio.sleep(2)
                await self._select_category()
                if await self._category_restricted():
                    logger.error("❌ 重选类目后受限提示仍在，停止重试")
                    break

            logger.info("\n" + "=" * 80)
            logger.info("📝 发布流程完成")
            logger.info("=" * 80)
            await asyncio.sleep(3)

        except Exception as e:
            error_msg = f"发布失败: {str(e)}"
            result["message"] = error_msg
            logger.error(f"❌ {error_msg}")
            logger.error(f"错误详情: {type(e).__name__}: {str(e)}")

            if self.page:
                try:
                    screenshot = await self.page.screenshot(full_page=True)
                    result["screenshot"] = base64.b64encode(screenshot).decode()
                except Exception:
                    pass

        finally:
            if should_close:
                await self.close()

        return result

    async def _upload_images(self, images: list):
        """上传商品图片列表（按原项目流程）"""
        logger.info(f"[步骤4] 📷 上传 {len(images)} 张商品图片...")

        add_image_selectors = [
            'span:has-text("添加首图")',
            'div:has-text("添加首图")',
            '[class*="upload-item"]',
            'button:has-text("添加")',
            'span:has-text("添加图片")',
            'div:has-text("添加图片")',
            'button:has-text("上传")',
            'span:has-text("上传")',
            'div:has-text("上传图片")',
            '[class*="upload"]',
            '[class*="image-upload"]',
            '[class*="upload-trigger"]',
            '.upload-btn',
            '.add-image-btn',
            '.upload-image',
            'i[class*="upload"]',
            'i[class*="image"]',
            'button[class*="upload"]',
            'button[class*="add"]',
            'svg[class*="upload"]',
            'text=添加图片',
            'text=上传图片',
            'text=添加首图',
            'text=上传',
        ]

        add_image_button = None
        for selector in add_image_selectors:
            try:
                add_image_button = await self.page.wait_for_selector(selector, timeout=3000)
                if add_image_button:
                    logger.info(f"✅ 找到上传按钮: {selector}")
                    break
            except Exception:
                continue

        if not add_image_button:
            file_input_selectors = [
                'input[type="file"][accept*="image"]',
                'input[type="file"]',
                'input[accept*="image"]',
                'input.file-input',
                'input[name*="file"]',
                'input[name*="image"]',
            ]

            file_input = None
            for selector in file_input_selectors:
                try:
                    file_input = await self.page.query_selector(selector)
                    if file_input:
                        logger.info(f"✅ 找到文件输入框: {selector}")
                        break
                except Exception:
                    continue

            if not file_input:
                all_inputs = await self.page.query_selector_all("input")
                logger.warning(f"⚠️ 未找到明确的上传按钮，页面共有 {len(all_inputs)} 个input")

                for inp in all_inputs:
                    try:
                        inp_type = await inp.get_attribute("type")
                        inp_accept = await inp.get_attribute("accept")
                        inp_name = await inp.get_attribute("name")
                        if inp_type == "file" or (inp_accept and "image" in inp_accept):
                            logger.info(
                                f"✅ 找到可能的文件输入框: type={inp_type}, accept={inp_accept}, name={inp_name}"
                            )
                            add_image_button = None
                            break
                    except Exception:
                        continue

                if add_image_button is None and not file_input:
                    raise Exception("未找到'添加首图'按钮或文件输入框")

        uploaded_count = 0
        for i, image_path in enumerate(images, 1):
            try:
                file_path = await self._resolve_upload_image_path(str(image_path))

                logger.info(f"上传第 {i}/{len(images)} 张图片: {file_path}")

                if not os.path.exists(file_path):
                    logger.warning(f"⚠️ 图片文件不存在: {file_path}")
                    continue

                file_input = None
                file_input_selectors = [
                    'input[type="file"][accept*="image"]',
                    'input[type="file"]',
                    'input[accept*="image"]',
                ]

                for selector in file_input_selectors:
                    try:
                        file_input = await self.page.query_selector(selector)
                        if file_input:
                            logger.info(f"找到文件输入框: {selector}")
                            break
                    except Exception:
                        continue

                if not file_input:
                    logger.error(f"未找到文件输入框，跳过第 {i} 张图片")
                    continue

                logger.info(f"正在上传图片 {i}（直接写入文件输入框，避免弹出系统选择窗口）...")
                await file_input.set_input_files(file_path)
                logger.info(f"✅ 已选择图片 {i}")

                await asyncio.sleep(5)

                success_indicators = [
                    'img[src*="upload"]',
                    '.imgList img',
                    '[class*="uploaded"] img',
                    '[class*="image-item"] img',
                    'img[src*="temp"]',
                    'img[class*="img"]',
                    '[class*="image"] img',
                    '[class*="photo"] img',
                    '[class*="thumb"] img',
                ]

                uploaded = False
                for indicator in success_indicators:
                    try:
                        uploaded_images = await self.page.query_selector_all(indicator)
                        if len(uploaded_images) >= i:
                            logger.info(f"✅ 图片 {i} 上传成功 (找到 {len(uploaded_images)} 张图片, 使用选择器: {indicator})")
                            uploaded = True
                            uploaded_count += 1
                            break
                    except Exception:
                        continue

                if not uploaded:
                    logger.warning(f"⚠️ 图片 {i} 上传状态不明确，继续")
                    uploaded_count += 1

                if i < len(images):
                    await asyncio.sleep(2)
                    continue_selectors = [
                        'span:has-text("添加细节图")',
                        'div:has-text("添加细节图")',
                        'span:has-text("添加")',
                        'div:has-text("添加")',
                        'button:has-text("添加")',
                    ]

                    continue_button = None
                    for selector in continue_selectors:
                        try:
                            continue_button = await self.page.query_selector(selector)
                            if continue_button:
                                btn_text = await continue_button.inner_text()
                                if "添加" in btn_text or "上传" in btn_text:
                                    logger.info(f"找到继续上传按钮: {btn_text}")
                                    await continue_button.click()
                                    await asyncio.sleep(1)
                                    break
                        except Exception:
                            continue

                    if not continue_button:
                        logger.warning("未找到继续上传按钮，尝试查找通用添加按钮")
                        add_image_button = await self.page.query_selector('span:has-text("添加")')
                        if add_image_button:
                            await add_image_button.click()
                            await asyncio.sleep(1)

            except Exception as e:
                logger.warning(f"⚠️ 图片 {i} 上传失败: {e}")
                continue

        if uploaded_count == 0:
            raise Exception("❌ 没有成功上传任何图片")

        logger.info(f"✅ 共上传 {uploaded_count}/{len(images)} 张图片")

    async def _set_item_address(self, item_data: dict):
        address = (item_data.get("address") or "").strip()
        expected_text = (item_data.get("address_expected_text") or "").strip()
        if not address:
            raise Exception("未获取到可用的宝贝所在地")

        if expected_text:
            logger.info(f"\n[步骤13] 📍 设置宝贝所在地，搜索关键词: {address}，期望文本: {expected_text}")
        else:
            logger.info(f"\n[步骤13] 📍 设置宝贝所在地，搜索关键词: {address}")

        trigger_selectors = [
            'div:has-text("宝贝所在地")',
            'span:has-text("宝贝所在地")',
            'label:has-text("宝贝所在地")',
            '[class*="location"]',
            '[class*="address"]',
            '[class*="地区"]',
        ]
        modal_selectors = [
            '.ant-modal-content',
            '.ant-modal-wrap',
            '[role="dialog"]',
        ]

        modal = None
        for selector in trigger_selectors:
            try:
                triggers = await self.page.query_selector_all(selector)
            except Exception:
                continue

            for trigger in triggers:
                try:
                    if not await trigger.is_visible():
                        continue

                    trigger_text = re.sub(r"\s+", " ", (await trigger.inner_text()).strip())
                    if selector in {'[class*="location"]', '[class*="address"]', '[class*="地区"]'} and '宝贝所在地' not in trigger_text:
                        continue

                    await trigger.click()
                    await asyncio.sleep(1)

                    for modal_selector in modal_selectors:
                        try:
                            current_modal = await self.page.query_selector(modal_selector)
                            if current_modal and await current_modal.is_visible():
                                modal = current_modal
                                logger.info(f"✅ 已打开宝贝所在地弹窗: {selector}")
                                break
                        except Exception:
                            continue

                    if modal:
                        break
                except Exception:
                    continue

            if modal:
                break

        if not modal:
            raise Exception("未找到宝贝所在地设置入口")

        input_selectors = [
            'input[placeholder*="请输入"]',
            'input[placeholder*="选择"]',
            'input[placeholder*="地址"]',
            'input',
        ]

        search_input = None
        for selector in input_selectors:
            try:
                inputs = await modal.query_selector_all(selector)
            except Exception:
                continue

            for current_input in inputs:
                try:
                    if not await current_input.is_visible():
                        continue
                    box = await current_input.bounding_box()
                    if not box or box.get("height", 0) < 20:
                        continue
                    search_input = current_input
                    logger.info(f"✅ 找到宝贝所在地搜索框: {selector}")
                    break
                except Exception:
                    continue

            if search_input:
                break

        if not search_input:
            raise Exception("未找到宝贝所在地搜索框")

        await search_input.click()
        await asyncio.sleep(0.3)
        try:
            await search_input.fill("")
        except Exception:
            await search_input.press("Control+A")
            await search_input.press("Backspace")
        await asyncio.sleep(0.4)
        await search_input.type(address, delay=150)
        await asyncio.sleep(2.5)

        input_box = None
        try:
            input_box = await search_input.bounding_box()
        except Exception:
            input_box = None

        option_selectors = [
            '.ant-list-item',
            '.ant-select-item-option',
            '[role="option"]',
            '[class*="list"] [class*="item"]',
            '[class*="option"]',
            'li',
            'div',
            'span',
            'button',
            'a',
        ]

        valid_options = []
        seen_texts = set()
        exclude_texts = {"宝贝所在地", address, "确定", "确认", "取消"}

        amap_container = None
        try:
            amap_container = await self.page.query_selector('.amap-sug-result')
            if amap_container and await amap_container.is_visible():
                amap_option_selectors = [
                    '.amap-sug-result [class*="item"]',
                    '.amap-sug-result li',
                    '.amap-sug-result div',
                    '.amap-sug-result span',
                ]
                amap_valid_options = []
                for selector in amap_option_selectors:
                    try:
                        options = await self.page.query_selector_all(selector)
                    except Exception:
                        continue

                    current_valid_options = []
                    for option in options:
                        try:
                            if not await option.is_visible():
                                continue

                            option_text = re.sub(r"\s+", " ", (await option.inner_text()).strip())
                            lines = [line.strip() for line in re.split(r"[\r\n]+", option_text) if line.strip()]
                            normalized_text = " / ".join(lines)
                            if not normalized_text or normalized_text in seen_texts or normalized_text in exclude_texts:
                                continue
                            if any(text in normalized_text for text in ["选择精准地址", "帮你推给更多同城买家", "宝贝所在地", "搜索", "清空", "常用地址", "附近地址"]):
                                continue
                            if len(normalized_text) < 2 or len(normalized_text) > 120:
                                continue
                            if len(lines) > 4:
                                continue

                            box = await option.bounding_box()
                            if not box:
                                continue
                            if box.get("height", 0) < 18 or box.get("height", 0) > 180:
                                continue
                            if box.get("width", 0) < 40:
                                continue

                            current_valid_options.append((normalized_text, option))
                            seen_texts.add(normalized_text)
                        except Exception:
                            continue

                    if current_valid_options:
                        amap_valid_options = current_valid_options
                        break

                if amap_valid_options:
                    valid_options = amap_valid_options
                    option_texts = [text for text, _ in valid_options]
                    if len(option_texts) <= 30:
                        logger.info(f"✅ 在高德地址候选列表中搜索到 {len(valid_options)} 个宝贝所在地候选: {option_texts}")
                    else:
                        logger.info(f"✅ 在高德地址候选列表中搜索到 {len(valid_options)} 个宝贝所在地候选，前10项: {option_texts[:10]}")
        except Exception:
            amap_container = None

        search_roots = [
            ("弹窗", modal),
            ("页面", self.page),
        ]

        if not valid_options:
            for root_name, root in search_roots:
                for selector in option_selectors:
                    try:
                        options = await root.query_selector_all(selector)
                    except Exception:
                        continue

                    current_valid_options = []
                    for option in options:
                        try:
                            if not await option.is_visible():
                                continue

                            option_text = re.sub(r"\s+", " ", (await option.inner_text()).strip())
                            lines = [line.strip() for line in re.split(r"[\r\n]+", option_text) if line.strip()]
                            normalized_text = " / ".join(lines)
                            if not normalized_text or normalized_text in seen_texts or normalized_text in exclude_texts:
                                continue
                            if any(text in normalized_text for text in ["选择精准地址", "帮你推给更多同城买家", "宝贝所在地", "搜索", "清空", "常用地址", "附近地址"]):
                                continue
                            if len(normalized_text) < 2 or len(normalized_text) > 80:
                                continue
                            if len(lines) > 3:
                                continue

                            box = await option.bounding_box()
                            if not box:
                                continue
                            if box.get("height", 0) < 18 or box.get("height", 0) > 160:
                                continue
                            if box.get("width", 0) < 40:
                                continue
                            if input_box:
                                if box.get("y", 0) + box.get("height", 0) <= input_box.get("y", 0):
                                    continue
                                if box.get("y", 0) - input_box.get("y", 0) > 700:
                                    continue
                                if box.get("x", 0) + box.get("width", 0) < input_box.get("x", 0) - 120:
                                    continue
                                if box.get("x", 0) > input_box.get("x", 0) + input_box.get("width", 0) + 360:
                                    continue

                            current_valid_options.append((normalized_text, option))
                            seen_texts.add(normalized_text)
                        except Exception:
                            continue

                    if current_valid_options:
                        valid_options = current_valid_options
                        option_texts = [text for text, _ in valid_options]
                        if len(option_texts) <= 30:
                            logger.info(f"✅ 在{root_name}中搜索到 {len(valid_options)} 个宝贝所在地候选: {option_texts}")
                        else:
                            preview_texts = option_texts[:10]
                            logger.info(f"✅ 在{root_name}中搜索到 {len(valid_options)} 个宝贝所在地候选，前10项: {preview_texts}")
                        break

                if valid_options:
                    break

        if not valid_options:
            visible_texts = []
            try:
                nearby_elements = await self.page.query_selector_all('div, li, span, button, a')
                for element in nearby_elements:
                    try:
                        if not await element.is_visible():
                            continue
                        text = re.sub(r"\s+", " ", (await element.inner_text()).strip())
                        if not text or text in visible_texts:
                            continue
                        box = await element.bounding_box()
                        if not box or not input_box:
                            continue
                        if box.get("y", 0) + box.get("height", 0) <= input_box.get("y", 0):
                            continue
                        if box.get("y", 0) - input_box.get("y", 0) > 700:
                            continue
                        if len(text) > 50:
                            continue
                        visible_texts.append(text)
                        if len(visible_texts) >= 8:
                            break
                    except Exception:
                        continue
            except Exception:
                visible_texts = []
            if visible_texts:
                logger.warning(f"⚠️ 未匹配到候选，搜索框附近可见文本: {visible_texts}")
            raise Exception(f"未找到“{address}”对应的宝贝所在地候选")

        candidate_options = valid_options
        confirm_selectors = [
            '.ant-modal-footer button.ant-btn-primary',
            '.ant-modal-footer button',
            'button:has-text("确定")',
            'button:has-text("确认")',
            'button:has-text("完成")',
            '[role="button"]:has-text("确定")',
            '[role="button"]:has-text("确认")',
        ]

        def _normalize_search_keyword(value: str) -> str:
            return re.sub(r"\s+$", "", value or "")

        def _sort_candidate_options(options):
            if not expected_text:
                return options

            normalized_expected_text = _normalize_search_keyword(expected_text)

            def _candidate_sort_key(option_item):
                option_text = _normalize_search_keyword(option_item[0])
                if option_text == normalized_expected_text:
                    return (0, len(option_text), 0)
                if option_text.startswith(normalized_expected_text):
                    return (1, len(option_text), 0)
                if normalized_expected_text in option_text:
                    return (2, len(option_text), option_text.find(normalized_expected_text))
                return (3, len(option_text), 0)

            return sorted(options, key=_candidate_sort_key)

        candidate_options = _sort_candidate_options(candidate_options)

        async def _refresh_address_candidates(search_keyword: str, retry_count: int = 0):
            search_value = search_keyword + (" " * retry_count)
            await search_input.click()
            await asyncio.sleep(0.5)
            try:
                await search_input.fill("")
            except Exception:
                await search_input.press("Control+A")
                await search_input.press("Backspace")
            await asyncio.sleep(0.4)
            await search_input.type(search_value, delay=150)
            await asyncio.sleep(2.5)

        async def _collect_current_candidate_options(search_keyword: str):
            normalized_search_keyword = _normalize_search_keyword(search_keyword)
            current_options = []
            current_seen = set()

            async def _append_options(options, max_length: int, max_lines: int, check_input_box: bool):
                for option in options:
                    try:
                        if not await option.is_visible():
                            continue

                        option_text = re.sub(r"\s+", " ", (await option.inner_text()).strip())
                        lines = [line.strip() for line in re.split(r"[\r\n]+", option_text) if line.strip()]
                        normalized_text = " / ".join(lines)
                        if not normalized_text or normalized_text in current_seen or normalized_text in exclude_texts:
                            continue
                        if any(text in normalized_text for text in ["选择精准地址", "帮你推给更多同城买家", "宝贝所在地", "搜索", "清空", "常用地址", "附近地址"]):
                            continue
                        if _normalize_search_keyword(normalized_text) == normalized_search_keyword:
                            continue
                        if len(normalized_text) < 2 or len(normalized_text) > max_length:
                            continue
                        if len(lines) > max_lines:
                            continue

                        box = await option.bounding_box()
                        if not box:
                            continue
                        if box.get("height", 0) < 18:
                            continue
                        if box.get("width", 0) < 40:
                            continue
                        if check_input_box and input_box:
                            if box.get("y", 0) + box.get("height", 0) <= input_box.get("y", 0):
                                continue
                            if box.get("y", 0) - input_box.get("y", 0) > 700:
                                continue
                            if box.get("x", 0) + box.get("width", 0) < input_box.get("x", 0) - 120:
                                continue
                            if box.get("x", 0) > input_box.get("x", 0) + input_box.get("width", 0) + 360:
                                continue

                        current_options.append((normalized_text, option))
                        current_seen.add(normalized_text)
                    except Exception:
                        continue

            try:
                amap_result = await self.page.query_selector('.amap-sug-result')
                if amap_result and await amap_result.is_visible():
                    amap_option_selectors = [
                        '.amap-sug-result [class*="item"]',
                        '.amap-sug-result li',
                        '.amap-sug-result div',
                        '.amap-sug-result span',
                    ]
                    for selector in amap_option_selectors:
                        try:
                            options = await self.page.query_selector_all(selector)
                        except Exception:
                            continue
                        await _append_options(options, 120, 4, False)
                        if current_options:
                            return current_options
            except Exception:
                pass

            for _, root in search_roots:
                for selector in option_selectors:
                    try:
                        options = await root.query_selector_all(selector)
                    except Exception:
                        continue
                    await _append_options(options, 80, 3, True)
                    if current_options:
                        return current_options

            return current_options

        async def _try_confirm_current_selection() -> bool:
            confirmed = False
            for selector in confirm_selectors:
                try:
                    confirm_button = await modal.query_selector(selector)
                    if confirm_button and await confirm_button.is_visible() and await confirm_button.is_enabled():
                        await confirm_button.click()
                        await asyncio.sleep(1)
                        logger.info("✅ 已确认宝贝所在地")
                        confirmed = True
                        break
                except Exception:
                    continue

            modal_visible = False
            try:
                modal_visible = await modal.is_visible()
            except Exception:
                modal_visible = False

            if not modal_visible:
                if confirmed:
                    logger.info("✅ 已确认宝贝所在地")
                else:
                    logger.info("✅ 宝贝所在地弹窗已关闭")
                return True

            return False

        # 候选可能有 20+ 个，每个失败后内层还要重新搜索一轮 → 实测能烧 19 分钟。
        # 限候选数 + 总时长，宁可快速失败也不要拖垮整批。
        _addr_deadline = asyncio.get_event_loop().time() + 150
        for selected_index, (selected_text, initial_option) in enumerate(candidate_options[:4], 1):
            if asyncio.get_event_loop().time() > _addr_deadline:
                logger.warning("⚠️ 宝贝所在地重试已达 150 秒上限，停止重试")
                break
            try:
                selected_option = initial_option

                logger.info(f"🎯 尝试选择宝贝所在地[{selected_index}/{len(candidate_options)}]: {selected_text}")
                await selected_option.click()
                await asyncio.sleep(1)

                if await _try_confirm_current_selection():
                    return

                logger.warning(f"⚠️ 当前候选选择后弹窗仍未关闭，继续尝试下一个: {selected_text}")

                retry_query = _normalize_search_keyword(selected_text)
                await _refresh_address_candidates(retry_query, selected_index - 1)
                retry_options = _sort_candidate_options(await _collect_current_candidate_options(retry_query))
                if not retry_options:
                    logger.warning(f"⚠️ 使用候选词重试后未找到可用候选，尝试下一个原始候选: {selected_text}")
                    continue

                for retry_index, (retry_text, retry_option) in enumerate(retry_options[:4], 1):
                    if asyncio.get_event_loop().time() > _addr_deadline:
                        logger.warning("⚠️ 宝贝所在地重试已达 150 秒上限，停止重试")
                        break
                    try:
                        logger.info(f"↪️ 使用候选词重试[{retry_index}/{len(retry_options)}]: {retry_text}")
                        await retry_option.click()
                        await asyncio.sleep(1)
                        if await _try_confirm_current_selection():
                            return
                        logger.warning(f"⚠️ 候选词重试后弹窗仍未关闭，继续尝试下一个: {retry_text}")
                    except Exception as retry_error:
                        logger.warning(f"⚠️ 候选词重试失败，继续下一个: {retry_text}, 错误: {retry_error}")
            except Exception as e:
                logger.warning(f"⚠️ 尝试宝贝所在地候选失败，继续下一个: {selected_text}, 错误: {e}")

        raise Exception(f"未找到可关闭宝贝所在地弹窗的“{address}”候选")

    async def _fill_description(self, item_data: dict):
        """填写宝贝描述（按原项目流程）"""
        desc_selectors = [
            'div[data-placeholder*="描述一下宝贝的品牌型号"]',
            'div[data-placeholder*="描述"]',
            'div[contenteditable="true"]',
            '.editor',
            '[class*="editor"]',
        ]

        desc_input = None
        for selector in desc_selectors:
            try:
                desc_input = await self.page.wait_for_selector(selector, timeout=5000)
                if desc_input:
                    is_contenteditable = await desc_input.evaluate('el => el.getAttribute("contenteditable")')
                    if is_contenteditable == "true" or selector.startswith('div[data-placeholder'):
                        logger.info(f"✅ 找到描述输入框: {selector}")
                        break
            except Exception:
                continue

        if not desc_input:
            raise Exception("未找到描述输入框")

        title = item_data.get("title", "")
        description = item_data.get("description", "")

        if title and description:
            full_description = f"{title}\n\n{description}"
        elif title:
            full_description = title
        else:
            full_description = description

        logger.info(f"描述内容: {full_description[:100]}...")
        await desc_input.click()
        await asyncio.sleep(0.5)
        await desc_input.evaluate(f"el => el.innerText = {json.dumps(full_description, ensure_ascii=False)}")
        # 只赋 innerText 不会触发 React 的 onChange，页面仍认为描述为空（右下角计数器停在 0/1500），
        # 提交时必填校验过不去 → 必须补发一次 input/change 事件
        await desc_input.evaluate(
            "el => { el.dispatchEvent(new InputEvent('input', {bubbles: true, cancelable: true}));"
            " el.dispatchEvent(new Event('change', {bubbles: true})); }"
        )

        logger.info("✅ 描述已填写")

    def _get_category_text_lines(self, text: str) -> list[str]:
        return [item.strip() for item in re.split(r"[\r\n]+", text or "") if item.strip()]

    def _split_category_text(self, text: str) -> list[str]:
        parts = []
        for value in self._get_category_text_lines(text):
            if value in {"分类", "*"}:
                continue
            parts.append(value)
        return parts

    def _normalize_category_text(self, text: str) -> str:
        parts = []
        for item in self._split_category_text(text):
            if item not in parts:
                parts.append(item)
        return " / ".join(parts)

    async def _get_current_category_text(self, category_selectors: list[str]) -> str:
        for selector in category_selectors:
            try:
                category_element = await self.page.query_selector(selector)
                if not category_element:
                    continue
                return self._normalize_category_text(await category_element.inner_text())
            except Exception:
                continue
        return ""

    async def _get_leaf_category_options(self, container=None, exclude_texts: set[str] | None = None):
        """读取类目下拉里的候选。

        关键修复（2026-09-26）：
        antd 的 Select 会把下拉面板渲染到 body 层的 portal（div.ant-select-dropdown），
        它并不在「分类」表单项内部。旧实现把调用方传进来的容器（= 分类表单项）当根节点，
        于是 query_selector_all('.ant-select-item-option') 永远返回 0，
        最后只能从表单项里捞到「当前已选中的那 1 个值」——
        这正是日志里「分类候选提取不足，仅找到 1 个候选」的真因。
        现在改为：优先在页面级「可见的 antd 下拉」里找候选。
        """
        excluded: set[str] = set()
        for text in (exclude_texts or []):
            normalized = self._normalize_category_text(text)
            if normalized:
                excluded.add(normalized)

        async def _collect(root) -> list:
            if root is None:
                return []
            try:
                options = await root.query_selector_all(
                    '.ant-select-item-option, .ant-select-item, [class*="ant-select-item"]'
                )
            except Exception:
                return []
            found: list = []
            seen: set[str] = set()
            for option in options:
                try:
                    if not await option.is_visible():
                        continue
                    text = self._normalize_category_text(await option.inner_text())
                    if not text or text in excluded or text in seen:
                        continue
                    box = await option.bounding_box()
                    if not box:
                        continue
                    if box.get("height", 0) <= 0 or box.get("width", 0) <= 0:
                        continue
                    # 只排掉明显不是「单条候选」的巨块容器
                    if box.get("height", 0) > 120:
                        continue
                    seen.add(text)
                    found.append((text, option))
                except Exception:
                    continue
            return found

        # 1) 页面级可见的 antd 下拉（portal），取候选最多的那个
        best: list = []
        try:
            dropdowns = await self.page.query_selector_all('.ant-select-dropdown')
        except Exception:
            dropdowns = []
        for dropdown in dropdowns:
            try:
                if not await dropdown.is_visible():
                    continue
            except Exception:
                continue
            got = await _collect(dropdown)
            if len(got) > len(best):
                best = got
        if best:
            return best

        # 2) 兼容旧调用：调用方给的容器；再兜底整页
        for root in (container, self.page):
            got = await _collect(root)
            if got:
                return got
        return []

    def _order_category_options(self, options: list) -> list:
        """把候选类目按「优先尝试」排序。

        平台会先自动识别一个类目；当它恰好是网页版发不了的那类时，老代码会一直
        卡在它身上。这里把实测可用的类目提前、已知受限的压到最后。
        """
        preferred = list(self.PREFERRED_CATEGORY_ORDER)

        def rank(item):
            name = item[0]
            if name in preferred:
                return (0, preferred.index(name))
            return (2 if name in self.BLOCKED_CATEGORIES else 1, name)

        return sorted(options, key=rank)

    async def _reopen_category_candidates(
        self,
        category_selectors: list[str],
        category_list_selectors: list[str],
        exclude_texts: set[str] | None = None,
    ):
        category_element = None
        current_selected_text = ""
        for selector in category_selectors:
            try:
                category_element = await self.page.query_selector(selector)
                if category_element:
                    try:
                        current_selected_text = self._normalize_category_text(await category_element.inner_text())
                    except Exception:
                        current_selected_text = ""
                    break
            except Exception:
                continue

        if not category_element:
            return []

        await category_element.click()
        await asyncio.sleep(2)

        category_list = None
        for selector in category_list_selectors:
            try:
                category_list = await self.page.query_selector(selector)
                if category_list:
                    break
            except Exception:
                continue

        if not category_list:
            return []

        all_excluded = set(exclude_texts or set())
        if current_selected_text:
            all_excluded.add(current_selected_text)
        return await self._get_leaf_category_options(category_list, exclude_texts=all_excluded)

    # 课程类目在网页版多受限：优先主动选中「电子资料」（也是这类课程的真实成交类目）
    PREFERRED_CATEGORY = '电子资料'
    BLOCKED_CATEGORIES = {
        'IT/编程/计算机考试培训', '其他职业资格认证培训', '其他技能培训',
        '办公软件&效率软件/电脑基础培训', '互联网产品与运营技能培训', '人力资源管理培训',
    }

    # 网页版实测「可发布」的类目（实测点击后无“网页版暂不支持”提示），
    # 按优先尝试顺序排列：类目下拉候选会按这个顺序排在前面。
    PREFERRED_CATEGORY_ORDER = (
        '电子资料',
        '其他闲置',
        '软件/程序/网站开发',
        'AI教学服务',
        'DeepSeek服务',
        'AI模型训练',
        'AI编程工具/服务',
    )

    async def _category_restricted(self) -> bool:
        """当前类目是否被网页版限制。

        实测（2026-09-26）：该提示的文案节点不是「叶子节点」（外层 div 还包着
        「点击展示二维码」等子节点），旧实现只扫「无子节点」的元素，永远命中不到 →
        一直漏报（页面明明显示被拦，代码却以为没事，于是点发布必然失败）。
        改成直接读整页已渲染文本；实测该文案会随真实选中的类目出现/消失，因此可作判据。
        """
        try:
            return bool(await self.page.evaluate(
                "() => (document.body.innerText || '').indexOf('网页版暂不支持发布此分类') >= 0"
            ))
        except Exception:
            return False

    async def _dropdown_open(self) -> bool:
        """当前是否有可见的 antd 下拉面板。"""
        try:
            return await self.page.locator('.ant-select-dropdown:visible').count() > 0
        except Exception:
            return False

    async def _close_category_dropdown(self) -> None:
        """关掉残留打开的类目下拉。

        实测踩坑：上一次没选中时下拉会一直开着，此时再点 .ant-select-selector
        不会「打开」而是把它「切换成关闭」→ 下一个候选永远找不到。
        """
        try:
            if await self._dropdown_open():
                await self.page.keyboard.press('Escape')
                await asyncio.sleep(0.8)
        except Exception:
            pass

    async def _find_dropdown_option(self, name: str):
        """在「当前可见的 antd 下拉」里按文本找候选，返回 Locator（找不到返回 None）。

        antd 的下拉面板挂在 body 层的 portal（div.ant-select-dropdown），
        候选是 .ant-select-item-option；虚拟列表一次只渲染十来个，故需要时先滚动。
        """
        try:
            popup = self.page.locator('.ant-select-dropdown:visible').last
            if await popup.count() == 0:
                return None
        except Exception:
            return None
        try:
            options = popup.locator('.ant-select-item-option')
            total = await options.count()
        except Exception:
            return None
        fallback = None
        for index in range(total):
            candidate = options.nth(index)
            try:
                if not await candidate.is_visible():
                    continue
                text = (await candidate.inner_text()).strip()
            except Exception:
                continue
            if text == name:
                return candidate
            if fallback is None and name in text:
                fallback = candidate
        return fallback

    async def _pick_category_by_name(self, name: str) -> bool:
        """打开类目下拉并选中指定类目。

        ant-select 只响应 mousedown，JS 的 el.click() 打不开下拉，必须用真实鼠标点击；
        下拉是虚拟列表（一次只渲染十来个），找不到目标就往下滚一格再试。
        """
        if not await self._dropdown_open():
            try:
                combo = await self.page.query_selector('[class*="categor"] .ant-select-selector')
                if not combo or not await combo.is_visible():
                    return False
                # 点击展开也要校验：antd 偶发吞掉这次点击（表现为毫无反应），
                # 先 Esc 复位再补点，最多 3 次
                opened = False
                for _attempt in range(3):
                    await combo.click()
                    await asyncio.sleep(1.8)
                    if await self._dropdown_open():
                        opened = True
                        break
                    await self._close_category_dropdown()
                if not opened:
                    logger.warning("⚠️ 类目下拉三次尝试均未展开")
                    return False
            except Exception as exc:
                logger.warning(f"⚠️ 打开类目下拉失败: {exc}")
                return False

        # 优先走「输入搜索」：推荐类目列表随标题变（AI 类标题推荐出来的全是受限的
        # AI 服务类目，「电子资料」等安全类目可能根本不在列表里），而 antd Select
        # 的搜索框能搜全量类目树。输入后候选被过滤，再走下方同一套点选校验；
        # 搜索不生效（不支持搜索/无匹配）就清空输入回退到滚动遍历，行为不变。
        try:
            search_input = await self.page.query_selector(
                '[class*="categor"] .ant-select-selector input'
            )
            if search_input:
                await search_input.fill(name)
                await asyncio.sleep(1.8)
                if await self._find_dropdown_option(name) is None:
                    try:
                        await search_input.fill("")
                    except Exception:
                        pass
                    await asyncio.sleep(0.8)
        except Exception:
            pass

        await asyncio.sleep(1.5)
        for attempt in range(6):
            # 必须用「真实鼠标点击」：实测 JS 的 el.click() 只会改下拉的显示值，
            # 闲鱼 React 内部仍然保留被禁的类目 → 页面上「网页版暂不支持发布此分类」
            # 的提示不消失，点发布照样被拦。Playwright 的 locator.click() 才是可信点击。
            try:
                option = await self._find_dropdown_option(name)
                if option is not None:
                    try:
                        await option.scroll_into_view_if_needed()
                    except Exception:
                        pass
                    # 点击后必须校验「选择框文本真的变了」：antd 偶发吞点击
                    # （候选节点重渲染/事件未命中），单击无效时升级为
                    # 坐标点击、mousedown 事件重放，直到选择框文本确实变化。
                    for click_try in range(3):
                        try:
                            if click_try == 0:
                                await option.click(timeout=8000)
                            elif click_try == 1:
                                box = await option.bounding_box()
                                if box:
                                    await self.page.mouse.click(
                                        box['x'] + box['width'] / 2,
                                        box['y'] + box['height'] / 2)
                                else:
                                    await option.click(timeout=8000)
                            else:
                                js = (
                                    "(el) => {"
                                    " const r = el.getBoundingClientRect();"
                                    " const o = {bubbles: true, cancelable: true, view: window,"
                                    " clientX: r.x + r.width / 2, clientY: r.y + r.height / 2, button: 0};"
                                    " el.dispatchEvent(new MouseEvent('mousedown', o));"
                                    " el.dispatchEvent(new MouseEvent('mouseup', o));"
                                    " el.dispatchEvent(new MouseEvent('click', o));"
                                    " }"
                                )
                                await option.evaluate(js)
                        except Exception as exc:
                            logger.warning(f"⚠️ 选择类目 {name} 第{click_try + 1}次点击异常: {exc}")
                        await asyncio.sleep(1.6)
                        current = await self._get_selected_category_text()
                        if current and (name in current or current in name):
                            return True
                        # 点击被吞后下拉可能已收起，重开一次再找
                        if not await self._dropdown_open():
                            await self._close_category_dropdown()
                            if not await self._open_category_dropdown():
                                break
                    # 三种点击都没生效 → 回到外层循环重新定位候选
                    continue
            except Exception as exc:
                logger.warning(f"⚠️ 选择类目 {name} 异常: {exc}")
            # 候选是虚拟列表，目标可能在下方还没渲染 → 对可见下拉面板滚动一格再找
            try:
                await self.page.evaluate("""() => {
                    const dds = Array.from(document.querySelectorAll('.ant-select-dropdown, [class*="dropdown"]'))
                        .filter(d => { const r = d.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
                    dds.forEach(d => {
                        for (const n of [d, ...d.querySelectorAll('*')]) {
                            if (n.scrollHeight > n.clientHeight + 5) n.scrollTop += 120;
                        }
                    });
                }""")
            except Exception:
                pass
            await asyncio.sleep(0.6)
        await self._close_category_dropdown()
        return False

    async def _get_selected_category_text(self) -> str:
        """读取「分类」选择框里当前已选中的文本。"""
        selectors = [
            '[class*="categor"] .ant-select-selection-item',
            '[class*="category"] .ant-select-selection-item',
            '[class*="Categor"] .ant-select-selection-item',
        ]
        for selector in selectors:
            try:
                element = await self.page.query_selector(selector)
                if not element:
                    continue
                text = self._normalize_category_text(await element.inner_text())
                if text:
                    return text
            except Exception:
                continue
        return ""

    async def _open_category_dropdown(self) -> bool:
        """真实鼠标点击 antd 的 .ant-select-selector，展开类目下拉。

        实测（2026-09-26 探针）：antd 的 Select 只响应真实鼠标点击，JS 的 el.click()
        展不开下拉；展开后的面板被渲染到 body 层的 portal（div.ant-select-dropdown），
        所以候选必须从「页面级可见的 .ant-select-dropdown」里读，不能从表单项里读。
        """
        selectors = [
            '[class*="categor"] .ant-select-selector',
            '[class*="category"] .ant-select-selector',
        ]
        for selector in selectors:
            try:
                element = await self.page.query_selector(selector)
                if not element or not await element.is_visible():
                    continue
                for _attempt in range(3):
                    await element.click()
                    await asyncio.sleep(1.8)
                    if await self._dropdown_open():
                        return True
                    await self._close_category_dropdown()
                return False
            except Exception:
                continue
        return False

    async def _confirm_category_selected(self, name: str) -> str:
        """确认类目真的被选中：返回确认后的类目文本，未选中则返回空串。"""
        await asyncio.sleep(2.0)
        current = await self._get_selected_category_text()
        if current and (name in current or current in name):
            return current
        return ""

    async def _select_category(self):
        """选择商品分类。

        背景：平台自动识别的类目经常是网页版发不了的（例如「IT/编程/计算机考试培训」），
        点发布会提示「网页版暂不支持发布此分类，请使用闲鱼APP扫码继续发布」，必须改选其他类目。
        实测可用类目见 PREFERRED_CATEGORY_ORDER。

        旧实现的两个坑（2026-09-26 修复，实测复现并确认）：
        1. 候选是从「分类表单项目」里找的，但 antd 的下拉面板挂在 body 层的 portal 上，
           表单项里只剩「当前已选中的那 1 个」→ 日志只会打印「仅找到 1 个候选」；
        2. 展开下拉点的是 [class*="category"] 这个外层容器，而不是 .ant-select-selector，
           结果下拉根本没展开 → 换类目必然失败、只能沿用被禁的自动识别类目。
        """
        logger.info("\n[步骤6] 📂 选择分类...")

        tried: list[str] = []
        best_effort = ""  # 能选中、但被判受限的类目（优先级最高的那个，最终兜底用）

        # 1) 点名尝试：按优先级打开下拉点选，再校验「确实选中 + 不受限」
        for name in self.PREFERRED_CATEGORY_ORDER:
            tried.append(name)
            if name in self._blocked_categories:
                logger.info(f"⏭️ 跳过已被发布拦截过的类目「{name}」")
                continue
            if not await self._pick_category_by_name(name):
                continue
            current = await self._confirm_category_selected(name)
            if not current:
                logger.warning(
                    "⚠️ 点选「%s」未生效（当前选中「%s」），继续尝试"
                    % (name, await self._get_selected_category_text())
                )
                continue
            if not best_effort and current not in self._blocked_categories:
                best_effort = current
            if await self._category_restricted():
                logger.warning(f"⚠️ 类目「{current}」网页版受限，继续尝试其他类目")
                continue
            logger.info(f"✅ 步骤6已选择分类: {current}")
            return

        # 2) 兜底：直接枚举页面级可见下拉的全部候选，按优先级逐个点选
        if await self._open_category_dropdown():
            options = await self._get_leaf_category_options(
                exclude_texts=set(tried) | self._blocked_categories)
            options = self._order_category_options(options)
            logger.info("兜底候选 %d 个: %s" % (len(options), [t for t, _ in options][:12]))
            for text, element in options:
                try:
                    await element.scroll_into_view_if_needed()
                    await element.click()
                except Exception:
                    continue
                current = await self._confirm_category_selected(text)
                if not current:
                    continue
                if not best_effort and current not in self._blocked_categories:
                    best_effort = current
                if not await self._category_restricted():
                    logger.info(f"✅ 步骤6已选择分类(兜底): {current}")
                    return
                logger.warning(f"⚠️ 兜底类目「{current}」受限，换下一个")

        # 3) 所有候选都被判受限：至少换成「优先级最高且能选中」的类目，
        #    绝不要继续沿用平台自动识别出来的那个受限类目（原代码就是这样卡死的）
        if best_effort:
            if await self._pick_category_by_name(best_effort):
                logger.warning(f"⚠️ 所有候选都提示受限，改为尽力尝试「{best_effort}」")
                return
            logger.warning("⚠️ 再次选中兜底类目失败")

        logger.warning("⚠️ 未能选出可用类目，保持平台自动识别结果继续发布")

    async def _fill_price(self, item_data: dict):
        """填写售价和原价（按原项目流程）"""
        logger.info("\n[步骤8] 💰 输入价格...")

        price = item_data.get("price", 0)
        logger.info(f"价格: {price}")

        price_selectors = [
            'input[placeholder*="价格"]',
            'input[placeholder*="售价"]',
            'input[placeholder*="多少钱"]',
            '.price input',
            '[class*="price"] input',
        ]

        price_input = None
        for selector in price_selectors:
            try:
                price_input = await self.page.wait_for_selector(selector, timeout=3000)
                if price_input:
                    logger.info(f"✅ 找到价格输入框: {selector}")
                    break
            except Exception:
                continue

        if price_input:
            await price_input.fill(str(price))
            logger.info("✅ 价格已输入")
        else:
            logger.warning("⚠️ 未找到价格输入框")

        logger.info("\n[步骤9] 💰 输入原价（可选）...")

        original_price = item_data.get("original_price", 0)
        if original_price and float(original_price) > 0:
            logger.info(f"原价: {original_price}")

            original_price_selectors = [
                'input[placeholder*="原价"]',
                'input[placeholder*="划线价"]',
                '.original-price input',
                '[class*="original-price"] input',
            ]

            original_price_input = None
            for selector in original_price_selectors:
                try:
                    original_price_input = await self.page.wait_for_selector(selector, timeout=3000)
                    if original_price_input:
                        logger.info(f"✅ 找到原价输入框: {selector}")
                        break
                except Exception:
                    continue

            if original_price_input:
                await original_price_input.fill(str(original_price))
                logger.info("✅ 原价已输入")
            else:
                logger.info("ℹ️ 未找到原价输入框，跳过（原价是可选的）")
        else:
            logger.info("ℹ️ 未设置原价，跳过")

    async def _fill_spec_and_stock(self, item_data: dict):
        """添加规格并填写库存（JS 优先：闲鱼发布页的库存必须挂在「商品规格」里）"""
        stock = int(item_data.get('stock') or 9999)
        spec_name = (item_data.get('spec_name') or '份数').strip()
        spec_value = (item_data.get('spec_value') or '1份').strip()
        price = item_data.get('price')
        logger.info(f"\n[步骤7] 📐 添加规格「{spec_name}:{spec_value}」并填写库存 {stock}...")

        # 1) 点「添加规格类型」（Playwright 真点击：React 忽略 JS 合成点击）
        clicked_ok = False
        for attempt in range(3):
            try:
                loc = self.page.locator('text=添加规格类型').first
                await loc.scroll_into_view_if_needed(timeout=5000)
                await loc.click(timeout=8000, force=True)
                clicked_ok = True
                logger.info(f"点击添加规格类型: True (attempt {attempt + 1})")
                break
            except Exception as e:
                logger.warning(f"点击添加规格类型失败(attempt {attempt + 1}): {str(e)[:90]}")
                await asyncio.sleep(1.5)
        await asyncio.sleep(2.5)
        # 点击后校验：是否出现「请选择规格类型」的下拉
        try:
            appeared = await self.page.evaluate(
                """() => {
                    const ph = Array.from(document.querySelectorAll('.ant-select-selection-placeholder'))
                        .some(e => (e.innerText||'').includes('规格类型'));
                    const anyTxt = (document.body.innerText||'').includes('请选择规格类型');
                    return {placeholder: ph, text: anyTxt};
                }""")
            logger.info(f"规格下拉是否出现: {appeared}")
        except Exception as e:
            logger.warning(f"校验规格下拉异常: {str(e)[:80]}")

        # 2) 转储 DOM 状态，再精确定位「请选择规格类型」下拉
        try:
            dump = await self.page.evaluate(
                """() => {
                    const vis = e => { const r = e.getBoundingClientRect(); return r.width > 5 && r.height > 5; };
                    const selects = Array.from(document.querySelectorAll('.ant-select')).map(s => ({
                        vis: vis(s), text: (s.innerText||'').trim().slice(0,30),
                        ph: (s.querySelector('.ant-select-selection-placeholder')||{}).innerText || ''
                    }));
                    const inputs = Array.from(document.querySelectorAll('input')).map(e => ({
                        vis: vis(e), ph: e.placeholder||'', cls: (e.className||'').toString().slice(0,40), val: e.value||''
                    })).filter(x => x.vis);
                    const phs = Array.from(document.querySelectorAll('.ant-select-selection-placeholder'))
                        .map(e => (e.innerText||'').trim()).slice(0, 6);
                    return {selects: selects.slice(0, 8), inputs: inputs.slice(0, 14), placeholders: phs};
                }""")
            logger.info(f"DOM转储: {dump}")
        except Exception as e:
            logger.warning(f"⚠️ DOM转储失败: {str(e)[:100]}")

        picked = ''
        try:
            opened = await self.page.evaluate(
                """() => {
                    // 策略1：placeholder 文本含“规格类型”的 ant-select
                    const phs = Array.from(document.querySelectorAll('.ant-select-selection-placeholder'));
                    let sel = phs.find(e => (e.innerText||'').includes('规格类型'));
                    let target = sel ? sel.closest('.ant-select') : null;
                    // 策略2：文本含“请选择规格类型”的容器
                    if (!target) {
                        target = Array.from(document.querySelectorAll('.ant-select'))
                            .find(s => (s.innerText||'').includes('请选择规格类型'));
                    }
                    // 策略3：最后一个可见的 ant-select
                    if (!target) {
                        const vis = Array.from(document.querySelectorAll('.ant-select')).filter(s => {
                            const r = s.getBoundingClientRect(); return r.width > 5 && r.height > 5;
                        });
                        target = vis[vis.length - 1] || null;
                    }
                    if (!target) return 'no-select-any';
                    const inp = target.querySelector('input');
                    if (!inp) return 'no-input';
                    inp.focus();
                    inp.dispatchEvent(new MouseEvent('mousedown', {bubbles: true}));
                    inp.click();
                    return 'opened';
                }""")
            await asyncio.sleep(2)
            picked = await self.page.evaluate(
                """(want) => {
                    const dds = Array.from(document.querySelectorAll('.ant-select-dropdown'))
                        .filter(d => d.offsetParent !== null);
                    const dd = dds[dds.length - 1];
                    if (!dd) return 'no-visible-dropdown';
                    const opts = Array.from(dd.querySelectorAll('.ant-select-item-option'));
                    if (!opts.length) return 'no-options';
                    const all = opts.map(o => (o.innerText||'').trim());
                    const hit = opts.find(o => (o.innerText||'').trim() === want) || opts[0];
                    hit.dispatchEvent(new MouseEvent('mousedown', {bubbles: true}));
                    hit.click();
                    return (hit.innerText||'').trim() + ' | 候选:' + all.join(',');
                }""", spec_name)
            logger.info(f"规格类型选择: open={opened} pick={picked}")
        except Exception as e:
            logger.warning(f"⚠️ 规格类型选择异常: {str(e)[:100]}")
        await asyncio.sleep(2.5)

        # 3) 填规格值（JS 原生 setter + React 事件）
        try:
            vres = await self.page.evaluate(
                """(val) => {
                    const inp = Array.from(document.querySelectorAll('input'))
                        .find(i => (i.placeholder||'').includes('请输入具体'));
                    if (!inp) return 'no-input';
                    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                    setter.call(inp, val);
                    inp.dispatchEvent(new Event('input', {bubbles: true}));
                    inp.dispatchEvent(new Event('change', {bubbles: true}));
                    inp.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', keyCode: 13, which: 13, bubbles: true}));
                    inp.dispatchEvent(new KeyboardEvent('keyup', {key: 'Enter', keyCode: 13, which: 13, bubbles: true}));
                    return 'set';
                }""", spec_value)
            logger.info(f"规格值设置: {vres}")
        except Exception as e:
            logger.warning(f"⚠️ 规格值设置异常: {str(e)[:100]}")
        await asyncio.sleep(3)

        # 4) 库存（JS 填 placeholder="0" 的可见输入框）
        filled = 0
        try:
            filled = await self.page.evaluate(
                """(stock) => {
                    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                    let n = 0;
                    document.querySelectorAll('input[placeholder="0"]').forEach(el => {
                        const r = el.getBoundingClientRect();
                        if (r.width > 10 && r.height > 5) {
                            setter.call(el, String(stock));
                            el.dispatchEvent(new Event('input', {bubbles: true}));
                            el.dispatchEvent(new Event('change', {bubbles: true}));
                            n++;
                        }
                    });
                    return n;
                }""", stock)
        except Exception as e:
            logger.warning(f"⚠️ 库存填写异常: {str(e)[:100]}")
        if filled:
            logger.info(f"✅ 库存已设为{stock}（{filled} 个规格行）")
        else:
            logger.warning("⚠️ 规格表未找到库存输入框，回退 _fill_stock")
            await self._fill_stock()

        # 5) 规格表里的价格（placeholder="0.00" 且当前为空）
        try:
            if price is not None:
                n = await self.page.evaluate(
                    """(price) => {
                        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                        let n = 0;
                        document.querySelectorAll('input[placeholder="0.00"]').forEach(el => {
                            const r = el.getBoundingClientRect();
                            if (r.width > 10 && r.height > 5 && (!el.value || el.value === '0.00')) {
                                setter.call(el, String(price));
                                el.dispatchEvent(new Event('input', {bubbles: true}));
                                el.dispatchEvent(new Event('change', {bubbles: true}));
                                n++;
                            }
                        });
                        return n;
                    }""", price)
                if n:
                    logger.info(f"✅ 规格价格已填 {price}（{n} 个）")
        except Exception as e:
            logger.warning(f"⚠️ 规格价格异常: {str(e)[:100]}")

    async def _fill_stock(self, stock: int = 9999):
        """填写库存（值来自素材配置，默认 9999）"""
        logger.info(f"\n[步骤9.5] 📦 填写库存为{stock}（虚拟产品）...")

        stock_selectors = [
            'input[placeholder*="库存"]',
            'input[aria-label*="库存"]',
            'input[placeholder*="数量"]',
            'input[aria-label*="数量"]',
            'input[name*="stock"]',
            'input[id*="stock"]',
            '[class*="stock"] input',
            '[class*="inventory"] input',
            'input[placeholder="0"]',
        ]

        stock_input = None
        for selector in stock_selectors:
            try:
                candidate = await self.page.wait_for_selector(selector, timeout=2000)
                if candidate:
                    stock_input = candidate
                    logger.info(f"✅ 找到库存输入框: {selector}")
                    break
            except Exception:
                continue

        if stock_input:
            try:
                await stock_input.click()
            except Exception:
                pass
            try:
                await stock_input.fill("")
            except Exception:
                try:
                    await stock_input.press("Control+A")
                    await stock_input.press("Backspace")
                except Exception:
                    pass
            await stock_input.fill(str(stock))
            logger.info(f"✅ 库存已设为{stock}")
        else:
            logger.info("ℹ️ 未找到库存输入框（无规格时为正常），库存按平台默认值")

    async def _set_free_shipping(self):
        """发货方式优先选无需快递（虚拟产品），找不到则回退包邮"""
        logger.info("\n[步骤12] 🚚 设置发货方式为无需快递（虚拟产品）...")

        no_express_selectors = [
            'button:has-text("无需快递")',
            'div:has-text("无需快递")',
            'button:has-text("不用快递")',
            'div:has-text("不用快递")',
            'button:has-text("无需物流")',
            'div:has-text("无需物流")',
            'button:has-text("自提")',
            'div:has-text("自提")',
        ]

        for selector in no_express_selectors:
            try:
                btn = await self.page.query_selector(selector)
                if btn:
                    await btn.click()
                    logger.info(f"✅ 已选择无需快递: {selector}")
                    return
            except Exception:
                continue

        logger.info("ℹ️ 未找到无需快递选项，回退包邮...")
        free_shipping_selectors = [
            'button:has-text("包邮")',
            'div:has-text("包邮")',
            '[class*="free-shipping"]',
            '[class*="包邮"]',
        ]

        free_shipping_btn = None
        for selector in free_shipping_selectors:
            try:
                free_shipping_btn = await self.page.query_selector(selector)
                if free_shipping_btn:
                    logger.info(f"✅ 找到包邮按钮: {selector}")
                    break
            except Exception:
                continue

        if free_shipping_btn:
            await free_shipping_btn.click()
            logger.info("✅ 已选择包邮")
        else:
            logger.warning("⚠️ 未找到包邮按钮")

    async def _click_publish_button(self, result: dict):
        """点击发布按钮并等待发布结果（按原项目流程）"""
        logger.info("\n[步骤14] 🎯 点击发布按钮...")

        # 原来这里只 query_selector('text=...') 不判可见性，DOM 里有残留节点就命中，
        # 然后盲点 retry_options[0]，会把已经选好的类目覆盖成另一个受限类目。
        # 2026-11-28：旧逻辑拿硬编码 BLOCKED_CATEGORIES 判断「残留提示」，但受限类目
        # 会随平台调整新增（如「AI办公提效工具」不在名单里）→ 误放行必被拦。
        # 受限文案随真实选中类目出现/消失（见 _category_restricted 注释），所以只要
        # 提示还在页面上，就视为当前类目受限：先改选再发布；改选失败由发布后
        # 的被拦重试循环兜底。
        if await self._category_restricted():
            current_cat = await self._get_current_category_text(['[class*="categoryText"]', '[class*="category"]'])
            logger.warning(f"⚠️ 发布前检测到类目受限提示（当前分类「{current_cat or '未知'}」），先改选类目")
            if await self._pick_category_by_name(self.PREFERRED_CATEGORY) and not await self._category_restricted():
                logger.info(f"✅ 已改选 {self.PREFERRED_CATEGORY}")
            else:
                logger.warning(f"⚠️ 快速改选 {self.PREFERRED_CATEGORY} 未通过校验，执行完整类目重选")
                await self._select_category()
                if await self._category_restricted():
                    logger.error("❌ 改选后受限提示仍在，继续尝试发布（由被拦重试兜底）")

        publish_selectors = [
            '.publish-button--KBpTVopQ',
            'button.publish-button--KBpTVopQ',
            'button:has-text("发布")',
            'button:has-text("立即发布")',
            'button.publish-btn',
            '.publish-btn button',
            'button[type="submit"]',
        ]

        publish_btn = None
        publish_btn_selector = None
        for selector in publish_selectors:
            try:
                publish_btn = await self.page.wait_for_selector(selector, timeout=5000)
                if publish_btn:
                    if await publish_btn.is_visible() and await publish_btn.is_enabled():
                        publish_btn_selector = selector
                        logger.info(f"✅ 找到发布按钮: {selector}")
                        break
            except Exception:
                continue

        if publish_btn:
            await self.page.screenshot(full_page=True)

            await asyncio.sleep(2)

            logger.info("🚀 点击发布按钮...")
            publish_target = self.page.locator(publish_btn_selector).first if publish_btn_selector else None
            if publish_target is None:
                raise Exception("未找到可用的发布按钮定位器")

            click_success = False
            try:
                await publish_target.click(timeout=8000)
                click_success = True
            except Exception as e:
                logger.warning(f"⚠️ Playwright 原生点击超时/失败: {e}")
                # Fallback 1: JavaScript click (bypasses anti-bot detection)
                try:
                    await self.page.evaluate(
                        f'''() => {{
                            const btn = document.querySelector("{publish_btn_selector}");
                            if (btn) {{ btn.click(); return true; }}
                            return false;
                        }}'''
                    )
                    click_success = True
                    logger.info("✅ JavaScript 点击发布按钮成功")
                except Exception as e2:
                    logger.warning(f"⚠️ JS 点击也失败: {e2}")
                    # Fallback 2: Dispatch mousedown/mouseup/click at bounding box
                    try:
                        box = await publish_target.bounding_box()
                        if box:
                            await self.page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                            click_success = True
                            logger.info("✅ 鼠标点击发布按钮成功")
                    except Exception as e3:
                        logger.error(f"❌ 所有点击方法都失败: {e3}")
                        raise Exception(f"无法点击发布按钮: {e} / {e2} / {e3}")

            if not click_success:
                raise Exception("发布按钮点击失败，所有方法均失败")

            logger.info("\n[步骤15] ⏳ 等待发布完成...")
            logger.info("等待5秒，让发布请求处理...")
            await asyncio.sleep(5)

            logger.info("检查页面是否跳转...")
            await asyncio.sleep(3)

            # 截图只用于留证，executor 并不会读 result["screenshot"]；
            # 而发布成功时页面正在跳转，full_page 截图会挂满 30 秒超时并把整次发布判成失败 → 加护栏
            try:
                screenshot_after = await self.page.screenshot(full_page=True, timeout=8000)
                result["screenshot"] = base64.b64encode(screenshot_after).decode()
            except Exception as shot_exc:
                logger.warning(f"⚠️ 发布后截图失败（不影响发布判定）: {shot_exc}")

            current_url = self.page.url
            logger.info(f"当前页面URL: {current_url}")

            page_text = await self.page.evaluate('() => document.body.innerText')

            is_item_page = '/item/' in current_url or 'id=' in current_url

            if is_item_page:
                result["success"] = True
                result["message"] = '商品发布成功（已跳转到商品详情页）'
                result["item_url"] = current_url

                item_id_match = re.search(r'id=(\d+)', current_url)
                if item_id_match:
                    result["item_id"] = item_id_match.group(1)

                logger.info("✅✅✅ 商品发布成功！")
                logger.info("✅ 已跳转到商品详情页")
                logger.info(f"✅ 商品链接: {current_url}")

                has_manage_buttons = '下架' in page_text and '删除' in page_text
                if has_manage_buttons:
                    logger.info("✅ 已找到下架和删除按钮，确认发布成功")
                    result["success_flag"] = 'detected_manage_buttons'
                else:
                    logger.info("⚠️ 未找到下架和删除按钮，但URL已跳转到商品详情页")
                    result["success_flag"] = 'url_jumped'

            elif '发布成功' in page_text or '已发布' in page_text:
                result["success"] = True
                result["message"] = '商品发布成功（页面显示成功提示）'
                logger.info("✅✅✅ 商品发布成功（页面显示成功提示）")

            elif '成功' in page_text and ('发布' in page_text or '上架' in page_text):
                result["success"] = True
                result["message"] = '商品发布成功（检测到成功提示）'
                logger.info("✅✅✅ 商品发布成功（检测到成功提示）")

            elif '发布失败' in page_text or '失败' in page_text or '错误' in page_text:
                result["success"] = False
                _hit = next((w for w in ('发布失败', '失败', '错误') if w in page_text), '失败')
                result["message"] = f'商品发布失败，页面显示错误提示（命中「{_hit}」）'
                result["failure_reason"] = 'error_message_detected'
                logger.error(f"❌ 商品发布失败，页面显示错误提示（命中「{_hit}」）")

            elif '发闲置' in current_url or 'publish' in current_url:
                result["success"] = False
                result["message"] = '可能发布失败（页面未跳转，仍停留在发布页）'
                result["failure_reason"] = 'page_not_redirected'
                # 扫码认证拦截（2026-11-30 新增）：闲鱼要求该账号手机扫码完成认证才可发布。
                # 这是账号级状态，重试无用，必须人工扫码；单独分类避免被当成普通失败重试。
                if '完成认证才可继续发布' in (page_text or '') or '请使用手机扫码进行认证' in (page_text or ''):
                    result["failure_reason"] = 'account_verify_required'
                    result["message"] = '发布被拦：该账号需手机扫码完成闲鱼认证后才可发布（请人工处理）'
                    logger.error("❌ 发布被拦：账号需手机扫码认证（完成认证才可继续发布）")
                elif '网页版暂不支持发布此分类' in (page_text or ''):
                    result["failure_reason"] = 'category_blocked_on_web'
                    result["message"] = '发布被拦：当前类目「网页版暂不支持发布此分类」'
                    logger.error("❌ 发布被拦：类目在网页版不可发布（网页版暂不支持发布此分类）")
                if result.get("failure_reason") == 'account_verify_required':
                    logger.warning("⚠️ 页面未跳转，仍停留在发布页（账号认证拦截，非内容/类目问题）")
                    # 保存截图便于人工查看弹窗/二维码
                    try:
                        await self.page.screenshot(path="/app/static/publish_verify_required.png", full_page=False)
                        logger.warning("📸 已保存认证拦截截图: /static/publish_verify_required.png")
                    except Exception:
                        pass
                    return
                logger.warning("⚠️ 可能发布失败")
                logger.warning("⚠️ 页面未跳转，仍停留在发布页")
                logger.warning(f"⚠️ 当前URL: {current_url}")
                logger.warning("⚠️ 页面文本片段: " + (page_text or "")[:800])
                try:
                    errs = await self.page.evaluate(
                        """() => {
                            const out = [];
                            const sels = ['.ant-form-item-explain-error', '[class*="explain-error"]',
                                          '[class*="error"]', '[class*="toast"]', '[class*="message"]',
                                          '[role="alert"]'];
                            sels.forEach(s => {
                                try {
                                    document.querySelectorAll(s).forEach(e => {
                                        const t = (e.innerText || '').trim();
                                        if (t && t.length <= 120 && !out.includes(t)) out.push(t);
                                    });
                                } catch (err) {}
                            });
                            return out.slice(0, 20);
                        }""")
                    if errs:
                        logger.warning(f"⚠️ 页面校验/提示文本: {errs}")
                    else:
                        logger.warning("⚠️ 页面上未找到校验/提示文本（可能是风控或无提示拦截）")
                except Exception as _e:
                    logger.warning(f"抓取页面提示失败: {str(_e)[:80]}")
                try:
                    await self.page.screenshot(path="/app/static/publish_fail.png", full_page=False)
                except Exception:
                    pass
                logger.warning("⚠️ 可能原因：宝贝所在地未设置、内容触发审核、账号风控等")

            else:
                result["success"] = False
                result["message"] = '无法确认发布状态'
                result["failure_reason"] = 'unknown'
                logger.warning("⚠️ 无法确认发布状态")
                logger.warning(f"⚠️ 当前URL: {current_url}")
                logger.warning(f"⚠️ 页面文本: {page_text[:200]}")
                logger.warning("⚠️ 可能原因：宝贝所在地未设置、内容触发审核、账号风控等")

        else:
            result["message"] = '未找到发布按钮'
            logger.error("❌ 未找到发布按钮")

    async def close_only_browser(self):
        """只关闭浏览器，不停止playwright"""
        try:
            if self.page:
                await self.page.close()
                self.page = None
            if self.context:
                await self.context.close()
                self.context = None
            if self.browser:
                await self.browser.close()
                self.browser = None
            logger.info("✅ 浏览器已关闭（保持playwright运行）")
        except Exception as e:
            logger.error(f"关闭浏览器时出错: {e}")
        finally:
            self._cleanup_temp_images()

    async def close(self):
        """关闭浏览器和playwright"""
        try:
            if self.page:
                await self.page.close()
            if self.context:
                await self.context.close()
            if self.browser:
                await self.browser.close()
            if self.playwright:
                await self.playwright.stop()
            self.is_initialized = False
            self.current_cookie = None
            logger.info("✅ 浏览器和playwright已关闭")
        except Exception as e:
            logger.error(f"关闭浏览器时出错: {e}")
        finally:
            self._cleanup_temp_images()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.close()
