package engine

import "testing"

func TestFrontendBrowserKeywordsDefaultAndOverride(t *testing.T) {
	t.Setenv("LOOPFORGE_BROWSER_KEYWORDS", "")
	if got := frontendBrowserKeywords(); len(got) == 0 {
		t.Fatal("expected default keywords when env is empty")
	}
	t.Setenv("LOOPFORGE_BROWSER_KEYWORDS", " 弹窗 , 错位 ,,")
	got := frontendBrowserKeywords()
	if len(got) != 2 || got[0] != "弹窗" || got[1] != "错位" {
		t.Fatalf("unexpected keywords: %#v", got)
	}
	t.Setenv("LOOPFORGE_BROWSER_KEYWORDS", " , ")
	if got := frontendBrowserKeywords(); len(got) == 0 {
		t.Fatal("expected fallback when env only has separators")
	}
}

func TestDeliverMRVerifyEnabledToggle(t *testing.T) {
	for _, v := range []string{"", "on", "true", "1", "yes"} {
		t.Setenv("LOOPFORGE_DELIVER_MR_VERIFY", v)
		if !deliverMRVerifyEnabled() {
			t.Fatalf("expected enabled for %q", v)
		}
	}
	for _, v := range []string{"off", "OFF", "false", "0"} {
		t.Setenv("LOOPFORGE_DELIVER_MR_VERIFY", v)
		if deliverMRVerifyEnabled() {
			t.Fatalf("expected disabled for %q", v)
		}
	}
}
