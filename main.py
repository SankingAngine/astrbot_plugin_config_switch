"""
AstrBot 配置切换插件 v2.2.0
增强版：每个配置（人格）拥有独立的对话数据，支持对话分支管理。

指令：
  /config                   - 查看帮助和可用配置
  /config <名称>            - 切换到指定配置（自动关联该配置的独立对话）
  /config list              - 列出当前配置下的所有对话
  /config switch <序号>     - 切换到当前配置下的指定对话
  /config new [标题]        - 在当前配置下创建新对话（自动为上一个对话命名）
  /config rename <序号> <名称> - 重命名指定对话
  /config autotitle [序号]  - AI 根据对话内容自动生成标题
  /config delete <序号>     - 删除指定对话
  /config info              - 查看当前对话详细信息
"""
import json
import re
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.star import Context, Star, register
from astrbot.api import logger, sp


@register("config_switch", "UnderGod", "配置切换增强版：独立对话数据 + 分支管理 + AI自动命名", "2.2.1")
class ConfigSwitchPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)

    # ── helpers ──────────────────────────────────────────────

    def _conv_mgr(self):
        return self.context.conversation_manager

    async def _curr_persona(self, umo: str) -> str | None:
        try:
            return await sp.get_async(scope="umo", scope_id=umo, key="persona")
        except Exception:
            return None

    async def _available_personas(self) -> list[str]:
        try:
            abconf = self.context.astrbot_config_mgr._get_abconf_data()
            return [meta["name"] for meta in abconf.values()]
        except Exception:
            return []

    async def _persona_convs(self, umo: str, persona: str):
        """返回某个 UMO 下指定 persona 的所有对话，按 updated_at 降序。
        优先返回该 persona 专属对话；没有专属对话时才纳入未分配（None）的旧数据。"""
        all_convs = await self._conv_mgr().get_conversations(unified_msg_origin=umo)
        matched = [c for c in all_convs if c.persona_id == persona]
        if not matched:
            matched = [c for c in all_convs if c.persona_id in (None, "")]
        matched.sort(key=lambda c: c.updated_at, reverse=True)
        return matched

    def _is_generic_title(self, title: str | None) -> bool:
        """判断标题是否为自动生成的通用标题（如 'XX 对话' 或 'XX 对话 #N'）"""
        if not title:
            return True
        return bool(re.match(r"^.+ 对话( #\d+)?$", title))

    async def _auto_title_conv(self, umo: str, cid: str) -> str | None:
        """用 LLM 根据对话内容自动生成标题。成功返回标题，失败返回 None。"""
        conv_mgr = self._conv_mgr()
        conv = await conv_mgr.get_conversation(umo, cid)
        if not conv or not conv.history:
            return None

        try:
            history = json.loads(conv.history)
        except Exception:
            return None

        if not history:
            return None

        # 取前 6 条用户/助手消息
        snippet_parts = []
        count = 0
        for msg in history:
            role = msg.get("role", "")
            content = msg.get("content", "")
            if role in ("user", "assistant") and content:
                label = "用户" if role == "user" else "助手"
                snippet_parts.append(f"{label}: {content}")
                count += 1
                if count >= 6:
                    break

        if not snippet_parts:
            return None

        dialogue = "\n".join(snippet_parts)

        try:
            prov_id = await self.context.get_current_chat_provider_id(umo)
            llm_resp = await self.context.llm_generate(
                chat_provider_id=prov_id,
                system_prompt="你是一个简洁的标题生成器。根据对话内容生成一个10字以内的中文标题，只输出标题本身，不加引号和任何解释。",
                prompt=f"为以下对话生成简短标题：\n\n{dialogue}\n\n标题：",
            )
            title = llm_resp.completion_text.strip()
            # 清理常见多余字符
            title = title.strip("「」""''\"\"《》 \n")
            if title and len(title) <= 20:
                return title
        except Exception as e:
            logger.warning(f"AI 自动命名失败: {e}")

        return None

    async def _ensure_persona_conv(self, umo: str, persona: str, event: AstrMessageEvent) -> str:
        """找到该 persona 最近的对话并切换过去；没有则创建一个新的。返回 cid。
        首次认领时，批量回填所有未分配（persona_id 为空）的旧对话。"""
        convs = await self._persona_convs(umo, persona)
        if convs:
            # 批量回填所有未分配对话到此 persona
            for c in convs:
                if not c.persona_id:
                    await self._conv_mgr().update_conversation(umo, c.cid, persona_id=persona)
            cid = convs[0].cid
            await self._conv_mgr().switch_conversation(umo, cid)
            return cid

        cid = await self._conv_mgr().new_conversation(
            umo,
            event.get_platform_id(),
            title=f"{persona} 对话",
            persona_id=persona,
        )
        return cid

    # ── /config 主入口 ───────────────────────────────────────

    @filter.command("config")
    async def handle_config(self, event: AstrMessageEvent):
        msg = (event.message_str or "").strip()
        args = msg[len("/config"):].strip()
        umo = event.unified_msg_origin
        available = await self._available_personas()

        # ── /config (no args) ────────────────────────────────
        if not args:
            curr = await self._curr_persona(umo)
            curr_line = f"\n当前配置: {curr}" if curr else ""
            yield event.plain_result(
                "用法:\n"
                "  /config <名称>            — 切换配置\n"
                "  /config list               — 列出对话\n"
                "  /config switch <序号>      — 切换对话\n"
                "  /config new [标题]         — 新建对话\n"
                "  /config autotitle [序号]   — AI 自动命名\n"
                "  /config rename <序号> <名称> — 重命名\n"
                "  /config delete <序号>      — 删除对话\n"
                "  /config info               — 对话详情\n"
                f"可用配置: {', '.join(available)}{curr_line}"
            )
            return

        # ── /config list ─────────────────────────────────────
        if args.lower() == "list":
            curr = await self._curr_persona(umo)
            if not curr:
                yield event.plain_result("❌ 当前未设置配置，请先使用 /config <名称> 切换配置")
                return

            convs = await self._persona_convs(umo, curr)
            curr_cid = await self._conv_mgr().get_curr_conversation_id(umo)

            if not convs:
                yield event.plain_result(f"📋 配置「{curr}」下暂无对话记录")
                return

            lines = [f"📋 配置「{curr}」的对话列表:"]
            for i, conv in enumerate(convs, 1):
                marker = " 👈 当前" if conv.cid == curr_cid else ""
                title = conv.title or "(无标题)"
                cid_short = conv.cid[:8]
                try:
                    hist = json.loads(conv.history) if conv.history else []
                    msg_n = len(hist)
                except Exception:
                    msg_n = 0
                lines.append(f"  [{i}] {title}  |  {cid_short}...  |  {msg_n} 条消息{marker}")

            lines.append(f"\n共 {len(convs)} 个对话  ·  switch / rename / autotitle / delete")
            yield event.plain_result("\n".join(lines))
            return

        # ── /config switch <index> ──────────────────────────
        if args.lower().startswith("switch"):
            idx_str = args[6:].strip()
            curr = await self._curr_persona(umo)
            if not curr:
                yield event.plain_result("❌ 当前未设置配置，请先使用 /config <名称> 切换配置")
                return
            if not idx_str:
                yield event.plain_result("用法: /config switch <序号>\n先用 /config list 查看对话列表")
                return

            convs = await self._persona_convs(umo, curr)
            if not convs:
                yield event.plain_result(f"❌ 配置「{curr}」下暂无对话")
                return

            try:
                idx = int(idx_str) - 1
                if idx < 0 or idx >= len(convs):
                    yield event.plain_result(f"❌ 序号超出范围 (1-{len(convs)})")
                    return
            except ValueError:
                yield event.plain_result("❌ 请输入有效序号，如 /config switch 1")
                return

            target = convs[idx]
            await self._conv_mgr().switch_conversation(umo, target.cid)
            event.stop_event()
            yield event.plain_result(
                f"✅ 已切换到对话 [{idx + 1}]: {target.title or '(无标题)'} ({target.cid[:8]}...)"
            )
            return

        # ── /config new [title] ──────────────────────────────
        if args.lower().startswith("new"):
            title = args[3:].strip()
            curr = await self._curr_persona(umo)
            if not curr:
                yield event.plain_result("❌ 当前未设置配置，请先使用 /config <名称> 切换配置")
                return

            # 自动为上一个对话命名
            prev_cid = await self._conv_mgr().get_curr_conversation_id(umo)
            auto_named_info = ""
            if prev_cid:
                prev_conv = await self._conv_mgr().get_conversation(umo, prev_cid)
                if prev_conv and self._is_generic_title(prev_conv.title):
                    try:
                        hist = json.loads(prev_conv.history) if prev_conv.history else []
                        if len(hist) >= 4:  # 至少有两轮对话才值得命名
                            auto_title = await self._auto_title_conv(umo, prev_cid)
                            if auto_title:
                                await self._conv_mgr().update_conversation(umo, prev_cid, title=auto_title)
                                auto_named_info = f"\n💡 上一个对话已自动命名为「{auto_title}」"
                    except Exception as e:
                        logger.debug(f"自动命名上一个对话失败: {e}")

            if not title:
                convs = await self._persona_convs(umo, curr)
                title = f"{curr} 对话 #{len(convs) + 1}"

            cid = await self._conv_mgr().new_conversation(
                umo,
                event.get_platform_id(),
                title=title,
                persona_id=curr,
            )
            event.stop_event()
            yield event.plain_result(
                f"✅ 已在「{curr}」下创建新对话: {title} ({cid[:8]}...){auto_named_info}"
            )
            return

        # ── /config autotitle [序号] ─────────────────────────
        if args.lower().startswith("autotitle"):
            rest = args[9:].strip()
            curr = await self._curr_persona(umo)
            if not curr:
                yield event.plain_result("❌ 当前未设置配置，请先使用 /config <名称> 切换配置")
                return

            convs = await self._persona_convs(umo, curr)
            if not convs:
                yield event.plain_result(f"❌ 配置「{curr}」下暂无对话")
                return

            if rest:
                try:
                    idx = int(rest) - 1
                    if idx < 0 or idx >= len(convs):
                        yield event.plain_result(f"❌ 序号超出范围 (1-{len(convs)})")
                        return
                except ValueError:
                    yield event.plain_result("❌ 请输入有效序号，如 /config autotitle 1")
                    return
                target_cid = convs[idx].cid
                target_idx = idx + 1
            else:
                target_cid = await self._conv_mgr().get_curr_conversation_id(umo)
                if not target_cid:
                    yield event.plain_result("❌ 当前无活跃对话")
                    return
                # find index
                target_idx = "?"
                for i, c in enumerate(convs, 1):
                    if c.cid == target_cid:
                        target_idx = i
                        break

            yield event.plain_result("🤖 正在分析对话内容生成标题...")
            new_title = await self._auto_title_conv(umo, target_cid)

            if new_title:
                await self._conv_mgr().update_conversation(umo, target_cid, title=new_title)
                event.stop_event()
                yield event.plain_result(f"✅ 对话 [{target_idx}] 已自动命名为「{new_title}」")
            else:
                yield event.plain_result("❌ 自动命名失败，对话内容不足或 LLM 调用出错，请手动 /config rename")

        # ── /config rename <序号> <名称> ────────────────────
        if args.lower().startswith("rename"):
            rest = args[6:].strip()
            curr = await self._curr_persona(umo)
            if not curr:
                yield event.plain_result("❌ 当前未设置配置，请先使用 /config <名称> 切换配置")
                return

            parts = rest.split(None, 1)
            if len(parts) < 2:
                yield event.plain_result("用法: /config rename <序号> <新名称>\n如: /config rename 1 工作讨论")
                return

            idx_str, new_title = parts[0], parts[1].strip()
            convs = await self._persona_convs(umo, curr)
            if not convs:
                yield event.plain_result(f"❌ 配置「{curr}」下暂无对话")
                return

            try:
                idx = int(idx_str) - 1
                if idx < 0 or idx >= len(convs):
                    yield event.plain_result(f"❌ 序号超出范围 (1-{len(convs)})")
                    return
            except ValueError:
                yield event.plain_result("❌ 请输入有效序号，如 /config rename 1 新名称")
                return

            target = convs[idx]
            await self._conv_mgr().update_conversation(umo, target.cid, title=new_title)
            event.stop_event()
            yield event.plain_result(
                f"✅ 对话 [{idx + 1}] 已重命名为「{new_title}」"
            )
            return

        # ── /config delete <序号> ──────────────────────────
        if args.lower().startswith("delete"):
            idx_str = args[6:].strip()
            curr = await self._curr_persona(umo)
            if not curr:
                yield event.plain_result("❌ 当前未设置配置，请先使用 /config <名称> 切换配置")
                return
            if not idx_str:
                yield event.plain_result("用法: /config delete <序号>\n先用 /config list 查看对话列表")
                return

            convs = await self._persona_convs(umo, curr)
            if not convs:
                yield event.plain_result(f"❌ 配置「{curr}」下暂无对话")
                return

            try:
                idx = int(idx_str) - 1
                if idx < 0 or idx >= len(convs):
                    yield event.plain_result(f"❌ 序号超出范围 (1-{len(convs)})")
                    return
            except ValueError:
                yield event.plain_result("❌ 请输入有效序号，如 /config delete 1")
                return

            target = convs[idx]
            target_title = target.title or "(无标题)"
            curr_cid = await self._conv_mgr().get_curr_conversation_id(umo)
            is_current = target.cid == curr_cid

            await self._conv_mgr().delete_conversation(umo, target.cid)

            if is_current:
                remaining = await self._persona_convs(umo, curr)
                if remaining:
                    next_cid = remaining[0].cid
                    await self._conv_mgr().switch_conversation(umo, next_cid)
                    event.stop_event()
                    yield event.plain_result(
                        f"✅ 已删除当前对话「{target_title}」\n"
                        f"📝 已自动切换到: {remaining[0].title or '(无标题)'} ({next_cid[:8]}...)"
                    )
                    return
                else:
                    event.stop_event()
                    yield event.plain_result(
                        f"✅ 已删除当前对话「{target_title}」\n"
                        f"📝 该配置下已无对话，下次发消息将自动创建新对话"
                    )
                    return

            event.stop_event()
            yield event.plain_result(f"✅ 已删除对话 [{idx + 1}]: {target_title}")
            return

        # ── /config info ─────────────────────────────────────
        if args.lower() == "info":
            curr = await self._curr_persona(umo)
            if not curr:
                yield event.plain_result("❌ 当前未设置配置")
                return

            cid = await self._conv_mgr().get_curr_conversation_id(umo)
            if not cid:
                yield event.plain_result(f"📋 配置: {curr}\n当前无活跃对话")
                return

            conv = await self._conv_mgr().get_conversation(umo, cid)
            convs = await self._persona_convs(umo, curr)
            idx_str = "?"
            for i, c in enumerate(convs, 1):
                if c.cid == cid:
                    idx_str = str(i)
                    break

            try:
                hist = json.loads(conv.history) if conv and conv.history else []
                msg_n = len(hist)
            except Exception:
                msg_n = 0

            yield event.plain_result(
                f"📋 配置: {curr}\n"
                f"📝 标题: {conv.title if conv else '(无标题)'}  (列表中第 {idx_str} 个)\n"
                f"🆔 ID: {cid[:16]}...\n"
                f"💬 消息数: {msg_n}"
            )
            return

        # ── /config <name> — 切换人格 ───────────────────────
        if available and args not in available:
            closest = [c for c in available if args in c]
            hint = f"可用: {', '.join(available)}"
            if closest:
                hint = f"你要切到 \"{closest[0]}\" 吗？可用: {', '.join(available)}"
            yield event.plain_result(f"❌ 未找到 \"{args}\"\n{hint}")
            return

        try:
            await sp.put_async(scope="umo", scope_id=umo, key="persona", value=args)
        except Exception as e:
            logger.error(f"切换配置失败: {e}")
            yield event.plain_result(f"❌ 切换失败: {e}")
            return

        cid = await self._ensure_persona_conv(umo, args, event)
        event.stop_event()
        yield event.plain_result(
            f"✅ 已切换到「{args}」\n📝 对话: {cid[:8]}..."
        )
