"""Shared local elite-pack manager for the installer and Workshop users."""
from collections import defaultdict
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
import json
import os
import tempfile
import time
import tkinter as tk
from tkinter import filedialog, messagebox

import elite_preload as preload
import preload_store as store
from trainer_core import VERSION, sha
import ui_kit as ui
from ui_kit import THEME, px


def _profile_dir(ca=None):
    root = Path(ca) if ca else Path(os.environ.get('APPDATA') or (Path.home() / 'AppData/Roaming')) / 'The Creative Assembly'
    for rel in ('Warhammer3/modprofiles', 'TWMM/modprofiles', 'TWMM'):
        folder = root / rel
        if folder.is_dir():
            return str(folder)
    return None


def summary(review):
    if review.error:
        return 'Mod 预加载检查未完成。' + ('启动前请先停用独立包。' if review.at_risk else '详见「查看日志」。')
    preview = review.preview
    result = f'Mod 预加载检查完成，合格 {len(preview.units)} 个，跳过 {len(preview.skipped)} 项。'
    if preview.modules.extras or preview.modules.army:
        result = f'预加载检查完成，精英 {len(preview.units)}、装备 {len(preview.gear)}、Buff {len(preview.buffs)}、军队技能 {len(preview.army)}，跳过 {len(preview.skipped)} 项。'
    selection = preview.inputs.selection
    if selection.fallback:
        result += selection.fallback
    if selection.omitted:
        result += f'另有 {len(selection.omitted)} 个 Mod 未参与预加载，详见清单。'
    if selection.partial:
        result += f'{len(selection.partial)} 个 Mod 已保留可用内容，详见清单。'
    if preview.warnings:
        result += f'原 Mod 有 {len(preview.warnings)} 项启动风险，请查看详情。'
    if review.uncertain:
        return result + '未找到启用清单，请核对独立包是否勾选。'
    if review.at_risk:
        if not preview.payload:
            return result + '没有可写入的内容，请先在启动器停用独立包。'
        return result + '已勾选的独立包缺失或不匹配，请先刷新或停用。'
    if review.matches:
        return result + ('独立包已匹配并勾选。' if preview.inputs.enabled else '独立包已匹配，尚未勾选。')
    if review.installed:
        return result + '旧包未勾选，启用前请先刷新。'
    return result + ('未生成独立包，保留动态扫描。' if preview.payload else '保留动态扫描。')


def describe(preview, search='', review=None):
    lines = []
    added = review.added if review else set()
    removed = review.removed if review else {}
    selection = preview.inputs.selection
    if not search:
        if review and review.installed and not preview.inputs.enabled and not review.uncertain:
            lines.append(('未在当前清单中启用 wh3pt_mod_elites.pack', 'warning'))
            lines.append(('预加载包已生成在游戏 data/ 目录，但当前所选清单未勾选它。请在启动器或 TWMM 的同一方案中勾选 wh3pt_mod_elites.pack 后再进游戏，否则游戏内会一直显示「未预加载」。', 'row'))
        if selection.fallback:
            lines.append((selection.fallback, 'heading'))
        if selection.manual:
            lines.append((f'手动选择，仅本窗口有效    {selection.manual}', 'heading'))
            lines.append(('请在启动游戏时使用同一方案。切换回自动可重新比较清单。', 'row'))
        if not selection.paths and not selection.omitted:
            lines.append(('没有已启用的第三方 Mod。请在管理器中启用并保存，或从「清单来源」打开 .twmods 方案。', 'warning'))
    for title, items, style in (
            ('未找到的 Mod', selection.missing, 'warning'),
            ('同名冲突，未选用', selection.ambiguous, 'warning'),
            ('无法读取，整包跳过', selection.unreadable, 'warning'),
            ('缺少前置，已跳过', selection.blocked, 'warning'),
            ('已保留可用内容，仅跳过异常条目', selection.partial, 'heading'),
            ('已重新定位', selection.recovered, 'heading')):
        matches = [item for item in items if search.casefold() in item.casefold()]
        if matches:
            lines.append((f'{title}    {len(matches)} 个', style))
            lines.extend((item, 'row') for item in matches)
    selection_match = bool(lines)
    if not search and (selection.missing or selection.ambiguous):
        lines.append((f'查找目录    ·    清单来源 {selection.source}', 'heading'))
        lines.extend((str(folder), 'row') for folder in selection.searched)
    if preview.scan:
        scan = preview.scan
        lines.append(('战役装备扫描    ·    ' + scan.status, 'heading'))
        if scan.live or scan.used:
            lines.append((f'本机 Mod 非坐骑匹配 {scan.matched} 条，目录采用战役补全 {len(scan.used)} 条。'
                          '效果、战旗和技能依赖仍以启用的 Pack 为准。', 'row'))
        lines.extend((line, 'warning') for line in sorted(scan.unresolved) if search.casefold() in line.casefold())
    if preview.warnings:
        lines.append(('原 Mod 有启动风险    ·    跳过副本后，原 Mod 仍可能引起崩溃', 'warning'))
        lines.append(('请先更新或停用下列来源包，再重新检查。', 'row'))
        lines.extend((s, 'row') for s in preview.warnings)
    if preview.skipped:
        lines.append((f'本次跳过    {len(preview.skipped)} 项', 'warning'))
        lines.extend((s, 'row') for s in preview.skipped)
    if preview.notes:
        lines.append(('自动适配与过滤', 'heading'))
        lines.extend((s, 'row') for s in preview.notes)
    if review and any(review.removed_extras):
        gear, buffs = review.removed_extras
        lines.append((f'本次将移除 {gear} 件装备、{buffs} 个 Buff，旧存档可能依赖这些记录。', 'warning'))
    if removed:
        lines.append((f'旧包中本次未收录的兵种    {len(removed)} 个    ·    旧存档可能需要这些兵种', 'warning'))
        lines.extend((f'    {source}    {key}', 'row') for key, source in sorted(removed.items()))
    groups = defaultdict(list)
    for item in preview.units:
        title = item['label'] or item['id']
        pool = '  ·  山海池' if item['shanhai'] else ''
        tag = '新增  ' if item['id'] in added else ''
        row = f"    {tag}{title}    {item['category_label']}{pool}    {item['id']}"
        if search.casefold() in (item['mod'] + row).casefold():
            groups[item['mod']].append(row)
    for category, entries in [('装备', preview.gear), ('Buff', preview.buffs), ('军队技能', preview.army)]:
        for item in entries:
            info = item.get('slot_label') or item.get('hint', '')
            if category == '装备':
                info = item.get('rarity_label', '') + ' · ' + info
            row = f"    {category}  {item['label']}    {info}    {item.get('key', item['id'])}"
            if search.casefold() in (item['mod'] + row).casefold():
                groups[item['mod']].append(row)
    for name, rows in sorted(groups.items()):
        lines.append((f'{name}    {len(rows)} 个', 'heading'))
        lines.extend((s, 'row') for s in rows)
    if not groups and not (search and selection_match):
        lines.append(('无匹配项目' if search else '未识别到符合条件的项目，现有文件会保留。', 'row'))
    if not search and preview.inputs.sources:
        lines.append(('本次读取顺序    ·    请与实际启动方案核对', 'heading'))
        lines.extend((f"    {i}.  {source['name']}", 'row') for i, source in enumerate(preview.inputs.sources, 1))
    if not search and selection.orders:
        lines.append(('启用清单    ·    每次仅读取一个来源', 'heading'))
        for item in selection.orders:
            lines.append((('当前    ' if item == selection.chosen else '            ') + item.label, 'row'))
    return lines


class Manager:
    def __init__(self, win, game, *, review=None):
        self.win, self.game = win, str(game or '')
        self.preview, self.previous, self.busy = None, '', False
        self.review = None
        self.order = None
        self.modified = False
        ui.setup(win)
        win.title(f'战锤 3 · Mod 预加载  v{VERSION}')
        win.minsize(px(660), px(480))
        ui.center_window(win, px(816), px(674))
        win.protocol('WM_DELETE_WINDOW', self.close)
        pad = px(22)
        head = tk.Frame(win, bg=THEME['bg'], padx=pad, pady=px(14))
        head.pack(fill='x')
        self.scan_btn = ui.Button(head, '重新扫描', self.refresh)
        self.scan_btn.pack(side='right')
        ui.label(head, '已安装主包 · Mod 预加载' if review else 'Mod 预加载', 'h1').pack(anchor='w')
        self.path_label = ui.EllipsisLabel(head, text=self.game, font=ui.font(win, 'sm'),
                                           fg=THEME['muted'], bg=THEME['bg'])
        self.path_label.pack(fill='x', pady=(px(4), 0))
        toggles = tk.Frame(head, bg=THEME['bg'])
        toggles.pack(fill='x', pady=(px(6), 0))
        self.source_btn = tk.Menubutton(toggles, text='清单来源  ·  自动  ▾', font=ui.font(win, 'sm'),
                                        bg=THEME['card'], fg=THEME['gold'], activebackground=THEME['input_bg'],
                                        activeforeground=THEME['gold'], padx=px(10), pady=px(4), bd=0)
        self.source_btn.pack(side='right')
        self.source_menu = tk.Menu(self.source_btn, tearoff=False, font=ui.font(win, 'sm'),
                                   bg=THEME['card'], fg=THEME['ink'], activebackground=THEME['input_bg'],
                                   activeforeground=THEME['gold'])
        self.source_btn.configure(menu=self.source_menu)
        self.options, self.buttons = {}, {}
        defaults = preload.Modules.for_preview()
        for key, label in (('elites', '精英'), ('gear', '装备（试用）'), ('buffs', '特殊 Buff（试用）'), ('army', '军队技能')):
            self.options[key] = tk.BooleanVar(win, getattr(defaults, key))
            btn = tk.Checkbutton(toggles, text=label, variable=self.options[key], command=self.refresh,
                bg=THEME['bg'], fg=THEME['ink'], activebackground=THEME['bg'],
                activeforeground=THEME['gold'], selectcolor=THEME['input_bg'],
                font=ui.font(win, 'body'), padx=0, highlightthickness=0)
            btn.pack(side='left', padx=(0, px(14)))
            self.buttons[key] = btn

        bottom = tk.Frame(win, bg=THEME['side'], padx=pad, pady=px(14))
        bottom.pack(side='bottom', fill='x')
        self.save_btn = ui.Button(bottom, '生成预加载包', self.save, variant='primary', min_width=142)
        self.save_btn.pack(side='right')
        self.close_btn = ui.Button(bottom, '关闭', self.close, variant='ghost')
        self.close_btn.pack(side='right', padx=px(8))
        self.remove_btn = ui.Button(bottom, '备份并移除', self.remove, variant='secondary')
        self.remove_btn.pack(side='left')
        self.restore_btn = ui.Button(bottom, '恢复备份', self.restore, variant='ghost')
        self.restore_btn.pack(side='left', padx=px(10))
        warning = ui.card(win, padx=14, pady=10)
        warning.pack(side='bottom', fill='x', padx=pad, pady=px(12))
        ui.label(warning, '仅用于单人战役   ·   安装器版与工坊版主包二选一', 'body_b', fg=THEME['gold']).pack(anchor='w')
        ui.label(warning, '仅扫描所选清单中已启用的 Mod。生成后请在同一方案勾选 wh3pt_mod_elites.pack。'
                 '\n更改 Mod 或顺序后请重新检查。Steam 直接启动时不会检查，请为旧档保留原包。', 'sm',
                 justify='left', fg=THEME['muted'], wraplength=px(590)).pack(anchor='w', pady=(px(3), 0))

        panel = ui.card(win, padx=14, pady=12)
        panel.pack(fill='both', expand=True, padx=pad)
        bar = tk.Frame(panel, bg=THEME['card'])
        bar.pack(fill='x')
        self.title = ui.label(bar, '正在准备…', 'em')
        self.title.pack(side='left')
        self.query = tk.StringVar(win)
        entry = tk.Entry(bar, textvariable=self.query, width=19, font=ui.font(win, 'body'),
                         bg=THEME['input_bg'], fg=THEME['ink'], insertbackground=THEME['gold'],
                         highlightthickness=1, highlightbackground=THEME['frame'], highlightcolor=THEME['gold'], bd=0)
        entry.pack(side='right', ipady=px(4))
        ui.label(bar, '搜索', 'sm', fg=THEME['muted']).pack(side='right', padx=px(6))
        self.query.trace_add('write', lambda *_: self.render())
        self.status = ui.label(panel, '', 'sm', anchor='w', justify='left', wraplength=px(590))
        self.status.pack(fill='x', pady=(px(3), px(9)))
        listing = tk.Frame(panel, bg=THEME['card'])
        listing.pack(fill='both', expand=True)
        scroll = tk.Scrollbar(listing, orient='vertical')
        scroll.pack(side='right', fill='y')
        self.text = tk.Text(listing, width=1, height=3, relief='flat', padx=px(9), pady=px(6),
                            bg=THEME['input_bg'], fg=THEME['muted'], wrap='word', font=ui.font(win, 'sm'),
                            yscrollcommand=scroll.set, cursor='arrow', state='disabled')
        self.text.pack(fill='both', expand=True)
        scroll.configure(command=self.text.yview)
        self.text.tag_configure('heading', font=ui.font(win, 'body_b'), foreground=THEME['gold'],
                                spacing1=px(6), spacing3=px(5))
        self.text.tag_configure('row', spacing3=px(4))
        self.text.tag_configure('warning', foreground=THEME['red'], spacing1=px(8), spacing3=px(5))
        if review is None:
            self.refresh(detect=True)
        else:
            self.ready(review)
            self.controls()

    def close(self):
        if self.busy:
            return
        if self.review and self.review.at_risk and not messagebox.askokcancel(
                '启动前需要处理独立包',
                '独立包仍可能被游戏加载，当前无法确认它与启用清单匹配。\n'
                '请在启动游戏前刷新，或在启动器取消勾选 wh3pt_mod_elites.pack。\n\n仍要关闭检查窗口吗？',
                parent=self.win):
            return
        self.win.destroy()

    def select_order(self, path):
        if self.busy:
            return
        self.order = path
        self.refresh()

    def open_profile(self):
        opts = dict(parent=self.win, title='选择抢先体验版中保存的启用方案',
                    filetypes=[('TWMM 方案', '*.twmods')])
        folder = _profile_dir()
        if folder:
            opts['initialdir'] = folder
        path = filedialog.askopenfilename(**opts)
        if path:
            self.select_order(Path(path))

    def update_orders(self, orders):
        menu = self.source_menu
        menu.delete(0, 'end')
        mode = '手动' if self.order else '自动'
        self.source_btn.configure(text=f'清单来源  ·  {mode}  ▾')
        menu.add_command(label='自动选择   ·   优先较新，空清单用另一版', command=lambda: self.select_order(None))
        menu.add_separator()
        for item in orders:
            menu.add_command(label=item.label, command=lambda path=item.path: self.select_order(path))
        if orders:
            menu.add_separator()
        menu.add_command(label='打开抢先体验版方案 (.twmods)…', command=self.open_profile)

    def render(self):
        if self.preview:
            self.show(describe(self.preview, self.query.get().strip(), self.review))

    def show(self, lines):
        self.text.configure(state='normal')
        self.text.delete('1.0', 'end')
        for line, tag in lines:
            self.text.insert('end', line + '\n', tag)
        self.text.configure(state='disabled')

    def controls(self):
        self.source_btn.configure(state='disabled' if self.busy else 'normal')
        for button in self.buttons.values():
            button.configure(state='disabled' if self.busy else 'normal')
        self.scan_btn.set_enabled(not self.busy)
        self.close_btn.set_enabled(not self.busy)
        self.save_btn.set_enabled(not self.busy and bool(self.review and self.review.can_save))
        self.remove_btn.set_enabled(not self.busy and bool(self.previous))
        self.restore_btn.set_enabled(not self.busy and bool(self.game))

    def run(self, title, job, done, *, keep_preview=False):
        if self.busy:
            return
        self.busy = True
        self.controls()
        self.title.configure(text=title)
        self.status.configure(text='正在核对本机游戏与启用的 Mod，请稍候。', fg=THEME['muted'])
        result = Queue()

        def worker():
            try:
                result.put((job(), None))
            except Exception as exc:
                result.put((None, str(exc) or type(exc).__name__))

        def poll():
            if not self.win.winfo_exists():
                return
            try:
                value, error = result.get_nowait()
            except Empty:
                self.win.after(75, poll)
                return
            self.busy = False
            if error:
                if keep_preview and self.review is not None:
                    self.ready(self.review)
                    messagebox.showerror('操作未完成', error, parent=self.win)
                else:
                    self.ready(store.Review(None, self.previous, error=error,
                                            uncertain=bool(self.review and self.review.at_risk)))
            else:
                done(value)
            if self.win.winfo_exists():
                self.controls()

        Thread(target=worker, daemon=True).start()
        self.win.after(75, poll)

    def modules(self):
        return preload.Modules(**{key: value.get() for key, value in self.options.items()})

    def refresh(self, detect=False):
        if self.busy:
            return
        self.previous, self.preview = '', None
        self.show([])
        game = self.game
        modules = None if detect else self.modules()
        order = self.order
        self.run('正在检查 Mod…', lambda: store.review(game, modules=modules, order=order), self.ready)

    def ready(self, review):
        self.review = review
        self.preview, self.previous = review.preview, review.previous
        preview = review.preview
        self.update_orders(preview.inputs.selection.orders if preview else review.orders)
        self.close_btn.set_text('关闭')
        if review.error:
            self.title.configure(text='检查未完成')
            self.save_btn.set_text('生成预加载包')
            text = '请查看下方原因，处理后重新扫描。'
            if review.at_risk:
                text = '启动游戏前请在启动器停用独立包，处理下方问题后重新扫描。'
            self.status.configure(text=text, fg=THEME['red'])
            self.show([(review.error, 'warning')])
            return
        special = sum(u['shanhai'] for u in preview.units)
        for key, option in self.options.items():
            option.set(getattr(preview.modules, key))
        self.title.configure(text=f'合格 {len(preview.units)} 个    ·    山海池 {special} 个    ·    跳过 {len(preview.skipped)} 项')
        if preview.modules.extras or preview.modules.army:
            self.title.configure(text=f'精英 {len(preview.units)} · 装备 {len(preview.gear)} · Buff {len(preview.buffs)} · 军队技能 {len(preview.army)} · 跳过 {len(preview.skipped)}')
        state = '未生成独立包，装备需生成并勾选后生效' if preview.modules.gear else '未生成独立包，仍可用精英动态扫描'
        if preview.army:
            state = '请生成并勾选预加载包后使用 Mod 军队技能刷新'
        if self.previous:
            if not preview.payload:
                state = '旧包已保留'
            else:
                state = '清单和内容匹配' if review.matches else f'需刷新，精英新增 {len(review.added)} 个，减少 {len(review.removed)} 个'
            if not review.uncertain:
                state += '，预加载包已勾选' if preview.inputs.enabled else '，请在同一方案勾选 wh3pt_mod_elites.pack'
        elif preview.inputs.enabled:
            state = '独立包已勾选但文件缺失'
        elif preview.payload:
            self.close_btn.set_text('暂不生成')
        if review.uncertain:
            state = '请在启动器保存启用清单，再重新扫描'
        elif review.at_risk:
            if not preview.payload:
                state += '。没有可写入的内容，请先停用'
            else:
                state += '。启动前请先刷新或停用' if self.previous else '。启动前请先生成或停用'
        if not preview.modules.elites and not preview.modules.extras and not preview.modules.army:
            self.title.configure(text='未选择预加载内容')
            state = ('原包仍保留。要全部关闭，请在启动器取消勾选独立包。' if self.previous
                     else '请选择需要预加载的内容。精英动态扫描仍可用。')
        selection = preview.inputs.selection
        source = selection.chosen.label if selection.chosen else selection.source or '未发现清单'
        if selection.omitted or selection.partial:
            state = f'整包跳过 {len(selection.omitted)} · 部分读取 {len(selection.partial)}。' + state
        unchecked = bool(self.previous and review.matches and not preview.inputs.enabled and not review.uncertain)
        status_fg = THEME['red'] if review.at_risk or preview.warnings or selection.omitted else (
            THEME['gold'] if unchecked else THEME['muted'])
        self.status.configure(text=f'{source}    ·    {len(preview.inputs.sources)} 个来源包    ·    {state}',
                              fg=status_fg)
        action = '刷新预加载包' if self.previous else '生成预加载包'
        if preview.scan and preview.scan.used:
            action = '补全并刷新预加载包' if self.previous else '补全并生成预加载包'
        self.save_btn.set_text(('已生成（去启动器勾选）' if unchecked else '已匹配') if review.matches else action)
        self.render()

    def _finish(self, text):
        def done(path):
            self.modified = True
            messagebox.showinfo('Mod 预加载', text + f'\n\n{path}', parent=self.win)
            self.refresh(detect=True)
        return done

    def save(self):
        game, preview = self.game, self.preview
        if self.busy or not self.review or not self.review.can_save:
            return
        prompt = f'将 {len(preview.units)} 个精英写入 data/{preload.NAME}，跳过 {len(preview.skipped)} 项。\n'
        if preview.modules.extras or preview.modules.army:
            prompt = (f'将 {len(preview.units)} 个精英、{len(preview.gear)} 件装备、{len(preview.buffs)} 个特殊 Buff、{len(preview.army)} 项军队技能'
                      f'写入 data/{preload.NAME}。跳过 {len(preview.skipped)} 项。请先用新档测试。\n')
        selection = preview.inputs.selection
        if selection.manual or selection.fallback:
            prompt += selection.fallback + f'本次使用 {selection.source}，请确认与实际启动方案一致。\n'
        if selection.omitted:
            prompt += (f'未找到 {len(selection.missing)} 个 Mod，同名冲突 {len(selection.ambiguous)} 个，'
                       f'缺少前置 {len(selection.blocked)} 个，无法读取 {len(selection.unreadable)} 个。'
                       f'本次只使用其余 {len(preview.inputs.sources)} 个来源包。'
                       '请核对清单，确认继续。此操作不会在启动器中停用这些 Mod。\n')
        if selection.partial:
            prompt += f'{len(selection.partial)} 个 Mod 存在异常条目，已保留可用内容。请核对跳过明细。\n'
        if selection.partial or selection.unreadable:
            prompt += '预加载不会修复原 Mod。请备份旧档并用新档测试。\n'
        if (self.review.installed or {}).get('extras'):
            gear, buffs = self.review.removed_extras
            if gear or buffs:
                prompt += f'本次将移除 {gear} 件装备、{buffs} 个 Buff，依赖这些记录的旧存档可能无法读取。\n'
            prompt += '旧存档可能依赖原装备和 Buff。请保留旧包与对应 Mod 组合。\n'
        if preview.warnings:
            prompt += '原 Mod 仍有启动风险。生成独立包不会修复原 Mod，请在进游戏前处理警告。\n'
        if self.review.removed:
            prompt += f'旧包中有 {len(self.review.removed)} 个兵种未收录，依赖这些兵种的旧存档可能无法读取。\n'
        prompt += '会先备份已有扩展包，保留原主包、Mod 清单和存档。请确认游戏已关闭。'
        if messagebox.askokcancel('生成独立预加载包', prompt, parent=self.win):
            result = ('已生成。请先处理原 Mod 启动风险，重新检查后再启用独立包。' if preview.warnings else
                      '已生成。请在启动器保留原 Mod 并勾选 wh3pt_mod_elites.pack。')
            self.run('正在生成并验证…', lambda: store.save(game, preview),
                     self._finish(result), keep_preview=True)

    def remove(self):
        game, previous = self.game, self.previous
        if previous and not self.busy and messagebox.askokcancel('备份并移除预加载包',
                '请先退出游戏。仅移除本工具生成的预加载包。旧档可能依赖它，恢复对应组合后再读旧档。',
                parent=self.win):
            self.run('正在备份…', lambda: store.remove(game, previous),
                     self._finish('已备份并移除。请在启动器取消勾选该包，主包将恢复动态扫描。备份位置如下。'),
                     keep_preview=True)

    def restore(self):
        game, previous = self.game, self.previous
        if self.busy:
            return
        try:
            folder = store.backups(game)
            if not folder.is_dir():
                messagebox.showinfo('恢复备份', '这个游戏目录尚无预加载包备份。', parent=self.win)
                return
            filename = filedialog.askopenfilename(parent=self.win, initialdir=folder, title='选择预加载包备份',
                                                   filetypes=[('预加载包备份', '*.pack')])
            if not filename:
                return
            meta = preload.inspect_pack(filename)
            extras = meta.get('extras', {})
            prompt = (f"恢复 v{meta['version']} 的 {len(meta['units'])} 个精英、"
                      f"{extras.get('gear', 0)} 件装备、{extras.get('buffs', 0)} 个 Buff 和 {meta.get('army', 0)} 项军队技能？\n"
                      '需要原游戏数据、Mod 和顺序一致，且通过当前检查。当前扩展包会先备份。')
        except (ValueError, OSError, KeyError) as exc:
            messagebox.showerror('恢复备份', str(exc), parent=self.win)
            return
        if messagebox.askokcancel('恢复预加载包', prompt, parent=self.win):
            self.run('正在验证备份…', lambda: store.restore(game, filename, previous, order=self.order),
                     self._finish('已恢复备份。请核对启动器中的勾选状态。'), keep_preview=True)


def open_manager(parent, game, *, review=None):
    win = tk.Toplevel(parent)
    win.transient(parent)
    manager = Manager(win, game, review=review)
    win.grab_set()
    return manager


def smoke(report, game):
    """Exercise the frozen UI and worker without pressing any file-changing button."""
    root = None
    try:
        ui.enable_dpi_awareness()
        root = tk.Tk()
        root.withdraw()
        manager = Manager(root, game)
        deadline = time.monotonic() + 120
        while manager.busy and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        preview = manager.preview
        if not preview or manager.busy:
            raise ValueError(manager.text.get('1.0', 'end').strip() or '扫描超时')
        if not manager.source_menu.index('end') or manager.order is not None:
            raise ValueError('启用清单菜单初始化失败')
        initial = manager.modules()
        if initial != preview.modules or initial != preload.Modules.for_preview(manager.review.installed):
            raise ValueError('预加载初始勾选与预览或已有包不一致')
        # Exercise all switches through the worker, ending with all on.
        steps = []
        for key, enabled in [('army', False), ('buffs', False), ('gear', False), ('elites', False),
                             ('gear', True), ('buffs', True), ('elites', True), ('army', True)]:
            if manager.options[key].get() != enabled:
                manager.buttons[key].invoke()
                while manager.busy and time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.01)
                preview = manager.preview
                if manager.busy or not preview or preview.modules != manager.modules():
                    raise ValueError(manager.text.get('1.0', 'end').strip() or '扩展扫描超时')
                opts = preview.modules
                if (getattr(opts, key) != enabled or (not opts.elites and preview.units)
                        or (not opts.gear and preview.gear) or (not opts.buffs and preview.buffs)
                        or (not opts.army and preview.army)):
                    raise ValueError('开关和预览结果不一致')
                steps.append([len(preview.units), len(preview.gear), len(preview.buffs), len(preview.army)])
        selection = preview.inputs.selection
        if selection.missing and '未找到的 Mod' not in manager.text.get('1.0', 'end'):
            raise ValueError('预加载窗口未列出缺失的 Mod')
        manager.query.set('山海池')
        special = sum(u['shanhai'] for u in preview.units)
        can_write = manager.review.can_save
        if manager.save_btn.enabled != can_write or (special and '山海池' not in manager.text.get('1.0', 'end')):
            raise ValueError('预加载窗口状态与扫描结果不符')
        # The installation path presents the exact same result without rescanning.
        ready = open_manager(root, game, review=manager.review)
        if ready.busy or ready.modules() != preload.Modules(True, True, True, True) or ready.preview is not preview or ready.save_btn.enabled != can_write:
            raise ValueError('安装后检查结果未能复用')
        ready.win.destroy()
        result = dict(version=VERSION, api=preload.API, initial=vars(initial), modules=vars(preview.modules), steps=steps,
                      source=selection.source, fallback=selection.fallback, order_count=len(selection.orders),
                      units=len(preview.units), skipped=preview.skipped, notes=preview.notes,
                      warnings=preview.warnings, gear=len(preview.gear), buffs=len(preview.buffs), army=len(preview.army),
                      shanhai=special, ui_checked=True, review_reused=True, sources=len(preview.inputs.sources),
                      missing=len(selection.missing), ambiguous=len(selection.ambiguous), blocked=len(selection.blocked),
                      unreadable=len(selection.unreadable), partial=len(selection.partial),
                      signature=preview.inputs.signature, sha256=sha(preview.payload))
        if preview.payload:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / preload.NAME
                path.write_bytes(preview.payload)
                if preload.inspect_pack(path)['signature'] != preview.inputs.signature:
                    raise ValueError('预加载包回读不一致')
    except Exception as exc:
        result = dict(error=str(exc))
    finally:
        if root:
            root.destroy()
    Path(report).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    if 'error' in result:
        raise SystemExit(1)
