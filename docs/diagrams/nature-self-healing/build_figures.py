from pathlib import Path
from html import escape
import json
import subprocess
import sys
from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parent
INK = '#252525'
GRAY = '#eeeeec'
BLUE = '#c4d9ed'
YELLOW = '#fff0c5'
GREEN = '#dfecd5'
PURPLE = '#e5d9eb'


class Figure:
    def __init__(self, height):
        self.h = height
        self.parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="183mm" height="{183*height/1200:.3f}mm" viewBox="0 0 1200 {height}">',
            '<defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 Z" fill="#777873"/></marker></defs>',
            f'<rect width="1200" height="{height}" fill="white"/>']

    def rect(self, id, x, y, w, h, fill, stroke='none', r=17):
        self.parts.append(f'<g id="{id}"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill}" stroke="{stroke}" stroke-width="1.4"/></g>')

    def text(self, x, y, s, size=20, bold=False, anchor='middle'):
        self.parts.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-family="Microsoft YaHei, Arial, sans-serif" font-size="{size}" font-weight="{700 if bold else 400}" fill="{INK}">{escape(s)}</text>')

    def box(self, id, x, y, w, h, title, sub='', fill='white'):
        self.rect(id, x, y, w, h, fill, '#999d99', 10)
        self.text(x+w/2, y+h/2-(4 if sub else -7), title, 19)
        if sub:
            self.text(x+w/2, y+h/2+23, sub, 16)

    def arrow(self, id, pts, dashed=False, thick=3):
        d = 'M'+' L'.join(f'{x},{y}' for x,y in pts)
        dash = ' stroke-dasharray="7 5"' if dashed else ''
        self.parts.append(f'<path id="{id}" d="{d}" fill="none" stroke="#777873" stroke-width="{thick}"{dash} marker-end="url(#arrow)"/>')

    def save(self, name):
        path=OUT/f'{name}.svg'
        path.write_text('\n'.join(self.parts+['</svg>']), encoding='utf-8')
        return path


def architecture():
    f=Figure(740)
    f.text(600, 31, 'KubernetesAgent 智能运维与安全自愈系统', 25, True)
    f.rect('c:entry',20,65,165,585,GRAY)
    f.text(102,99,'交互与事件入口',21,True)
    f.box('n:ui',35,125,135,88,'运维工作台','Vue / 工单会话')
    f.box('n:rca',35,282,135,70,'根因定位结果')
    f.box('n:alarm',35,377,135,70,'外部告警')
    f.box('n:manual',35,472,135,70,'人工任务')
    f.text(102,607,'统一故障接入',17)

    f.rect('c:model',230,65,710,98,YELLOW)
    f.text(585,95,'模型与运维知识支持',21,True)
    f.text(585,131,'大语言模型推理  /  运维知识检索',19)
    f.rect('c:agent',230,205,330,275,BLUE)
    f.text(395,239,'独立 Agent 服务',22,True)
    f.text(395,269,'LangGraph / 持久化会话',17)
    f.box('n:diagnose',250,295,135,67,'诊断 Agent')
    f.box('n:plan',405,295,135,67,'规划 Agent')
    f.arrow('e:reason-plan',[(385,328),(403,328)],thick=2)
    f.text(395,404,'证据分析 → 工具调用 → 结果观察',17)
    f.arrow('e:agent-loop',[(510,419),(510,445),(280,445),(280,419)],True,2)
    f.text(395,438,'多轮诊断与方案修订',16)

    f.rect('c:control',610,205,330,275,GREEN)
    f.text(775,239,'工单控制面',22,True)
    f.text(775,269,'FastAPI / 确定性业务状态机',17)
    f.box('n:orders',630,292,290,58,'上下文、版本与策略管理')
    f.box('n:approval',630,365,135,78,'验证与审批','沙箱 / dry-run')
    f.box('n:execute',785,365,135,78,'受限执行','复核 / 幂等对账')
    f.arrow('e:approval-execute',[(765,403),(783,403)],thick=2)
    f.arrow('e:orders-approval',[(697,350),(697,363)],thick=2)

    f.rect('c:outcome',985,65,195,585,PURPLE)
    f.text(1082,99,'效果验证与处置',21,True)
    f.box('n:health',1000,190,165,88,'健康观察','资源状态＋业务指标')
    f.arrow('e:health-outcome',[(1082,278),(1082,324)])
    f.text(1082,351,'恢复确认',20)
    f.text(1082,409,'条件满足：有限补偿',17)
    f.text(1082,467,'异常 / 证据不足',17)
    f.arrow('e:escalation',[(1082,481),(1082,523)])
    f.text(1082,551,'人工接管',20)
    f.text(1082,608,'审计与闭环记录',17)

    f.rect('c:infra',230,525,710,125,YELLOW)
    f.text(585,555,'Kubernetes 微服务与观测基础设施',21,True)
    f.box('n:read',248,577,320,53,'只读 MCP / 指标 / 日志 / 事件')
    f.box('n:write',600,577,320,53,'受限执行器 → Deployment')

    f.rect('c:db',230,685,710,39,GRAY, r=10)
    f.text(585,711,'PostgreSQL：工单 / 上下文 / 计划 / 会话 / 审计',18)
    f.arrow('e:entry-control',[(185,181),(775,181),(775,203)])
    f.arrow('e:event-ingress',[(170,317),(200,317),(200,181),(228,181)],thick=2)
    f.arrow('e:alarm-ingress',[(170,412),(200,412),(200,317)],thick=2)
    f.arrow('e:manual-ingress',[(170,507),(200,507),(200,412)],thick=2)
    f.arrow('e:model-agent',[(395,163),(395,203)])
    f.arrow('e:agent-control',[(560,294),(608,294)])
    f.text(584,283,'方案',16)
    f.arrow('e:control-agent',[(610,337),(562,337)],True,2)
    f.text(584,364,'修订',16)
    f.arrow('e:agent-read',[(270,480),(270,575)])
    f.text(353,507,'只读工具调用',16)
    f.arrow('e:execute-cluster',[(910,443),(910,575)])
    f.text(852,507,'授权动作',16)
    f.arrow('e:control-observe',[(940,234),(998,234)])
    f.text(600,670,'实线：业务调用或数据流    虚线：迭代反馈；Agent 不持有集群写权限',16)
    return f.save('architecture')


def workflow():
    f=Figure(690)
    f.text(600,31,'KubernetesAgent 安全自愈闭环',25,True)
    f.rect('c:input',20,65,165,553,GRAY)
    f.text(102,100,'故障任务接入',21,True)
    for i,t in enumerate(['根因定位结果','外部告警','人工任务']):
        f.box(f'n:source-{i}',35,143+i*111,135,70,t)
    f.text(102,559,'工单与上下文',18)

    f.rect('c:planning',230,65,710,154,BLUE)
    f.text(585,98,'① Agent 诊断与修复规划',22,True)
    f.box('n:context',249,121,184,72,'故障上下文','资源 / 指标 / 日志 / 事件')
    f.box('n:agent',465,121,205,72,'诊断与规划 Agent','证据推理 / 只读工具 / 知识')
    f.box('n:candidate',702,121,219,72,'修复候选方案','证据引用 / 参数 / 恢复要求')
    f.arrow('e:input',[(185,157),(247,157)],thick=5)
    f.arrow('e:context-agent',[(433,157),(463,157)])
    f.arrow('e:agent-candidate',[(670,157),(700,157)])
    f.arrow('e:revise',[(810,193),(810,209),(568,209),(568,195)],True,2)

    f.rect('c:validation',230,265,710,112,YELLOW)
    f.text(585,297,'② 控制面安全校验',22,True)
    for id,x,t in [('policy',705,'策略校验'),('sandbox',477,'隔离沙箱'),('dry-run',249,'服务端 dry-run')]:
        f.box('n:'+id,x,318,216,42,t)
    f.arrow('e:policy-sandbox',[(705,339),(695,339)],thick=2)
    f.arrow('e:sandbox-dry',[(477,339),(467,339)],thick=2)
    f.arrow('e:submit',[(880,193),(880,316)])
    f.text(650,247,'选定计划与版本绑定',17)

    f.rect('c:execution',230,423,710,112,GREEN)
    f.text(585,455,'③ 精确授权与受限执行',22,True)
    for id,x,t in [('approve',249,'精确审批'),('recheck',477,'执行前复核'),('execute',705,'受限执行与对账')]:
        f.box('n:'+id,x,476,216,42,t)
    f.arrow('e:approve-recheck',[(465,497),(475,497)],thick=2)
    f.arrow('e:recheck-execute',[(693,497),(703,497)],thick=2)
    f.arrow('e:validated',[(340,360),(340,474)])
    f.text(426,406,'校验通过后推进',17)

    f.rect('c:verify',985,65,195,553,PURPLE)
    f.text(1082,99,'④ 健康观察',21,True)
    f.text(1082,140,'资源状态＋业务指标',17)
    f.box('n:restored',1000,183,165,63,'恢复确认与关闭')
    f.text(1082,287,'未恢复且满足补偿条件',16)
    f.arrow('e:not-healthy',[(1082,303),(1082,329)])
    f.box('n:compensate',1000,345,165,79,'有限补偿','仅满足授权条件的扩容')
    f.text(1082,451,'补偿失败或状态冲突',15)
    f.arrow('e:manual',[(1082,457),(1082,477)],thick=2)
    f.box('n:manual',1000,479,165,63,'人工处置与接管')
    f.text(1082,579,'不满足补偿条件：转人工',15)
    f.text(1082,603,'补偿完成后继续健康验证',15)
    f.arrow('e:observe',[(921,497),(963,497),(963,140),(983,140)])
    f.text(585,574,'执行范围：Deployment 扩容 / 滚动重启',19)
    f.text(585,607,'校验失败返回修订；审批拒绝、状态冲突或重启失败转人工处理',17)
    f.rect('c:audit',230,646,950,32,GRAY,r=9)
    f.text(705,669,'全程记录：工单状态 · 证据快照 · 计划版本 · 审批授权 · 执行账本 · 验证结果',17)
    return f.save('workflow')


def export(paths):
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='msedge', headless=True)
        page=browser.new_page(viewport={'width':1250,'height':900},device_scale_factor=3)
        for path in paths:
            svg=path.read_text(encoding='utf-8')
            page.set_content('<html><head><style>@page{margin:0}html,body{margin:0;padding:0;}svg{display:block;width:1200px;height:auto;}</style></head><body>'+svg+'</body></html>')
            page.evaluate('document.fonts.ready')
            bounds=page.locator('svg').bounding_box()
            page.locator('svg').screenshot(path=str(path.with_suffix('.png')))
            page.add_style_tag(content='svg{width:183mm;}')
            height=183*float(bounds['height'])/1200
            page.pdf(path=str(path.with_suffix('.pdf')),width='183mm',height=f'{height:.3f}mm',print_background=True,margin={'top':'0','bottom':'0','left':'0','right':'0'})
            audit=Path.home()/'.codex/skills/nature-figure/scripts/audit_svg_schematic.py'
            result=subprocess.run([sys.executable,str(audit),str(path),'--max-pt','12','--json'],capture_output=True,text=True,encoding='utf-8')
            path.with_suffix('.audit.json').write_text(result.stdout,encoding='utf-8')
            print(path.name, 'audit exit', result.returncode)
            if result.returncode:
                raise RuntimeError(result.stdout+result.stderr)
        browser.close()


if __name__=='__main__':
    export([architecture(),workflow()])
