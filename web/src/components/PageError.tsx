import { Component, type ReactNode } from "react";

/** One page failing (a lost connection while it loads) leaves the sidebar and the other pages working. */
export class PageError extends Component<{ children: ReactNode; resetKey: string }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidUpdate(prev: { resetKey: string }) { if (prev.resetKey !== this.props.resetKey && this.state.failed) this.setState({ failed: false }); }
  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <div className="grid h-full place-items-center px-6 text-center">
        <div>
          <p className="text-[15px] text-ink">这个页面没有加载出来</p>
          <p className="mt-1 text-[13px] text-muted">可能是网络断了，或者 Recall 刚更新过。</p>
          <button type="button" onClick={() => location.reload()} className="mt-4 h-9 rounded-[10px] bg-ink px-4 text-[14px] text-white">刷新</button>
        </div>
      </div>
    );
  }
}
