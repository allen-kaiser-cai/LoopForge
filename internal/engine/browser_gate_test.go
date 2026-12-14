package engine

import "testing"

func TestLooksFrontendText(t *testing.T) {
	t.Parallel()
	frontend := []string{
		"【场景定义】筛选区缺少「重置」入口",
		"列表分页后第 21/22 页错误显示暂无数据",
		"按钮文案错别字",
		"H5 页面弹窗遮挡输入框",
	}
	for _, s := range frontend {
		if !looksFrontendText(s) {
			t.Fatalf("expected frontend: %q", s)
		}
	}
	backend := []string{
		"Excel 导出等级统计为 null",
		"xxl-job 删除关联任务超时",
		"支付回调签名校验失败",
	}
	for _, s := range backend {
		if looksFrontendText(s) {
			t.Fatalf("expected backend: %q", s)
		}
	}
}
