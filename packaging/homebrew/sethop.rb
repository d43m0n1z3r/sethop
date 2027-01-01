class Sethop < Formula
  include Language::Python::Virtualenv

  desc "Cross-platform installer, mode switcher, and terminal dashboard for openhop"
  homepage "https://github.com/d43m0n1z3r/sethop"
  url "https://github.com/d43m0n1z3r/sethop/releases/download/v1.10.0/sethop-1.10.0.tar.gz"
  sha256 "REPLACE_WITH_SHA256_FROM_RELEASE_SHA256SUMS"
  license "MIT"

  depends_on "python@3.12"

  def install
    virtualenv_install_with_resources
  end

  def caveats
    <<~EOS
      Homebrew manages only the sethop CLI and TUI package files.
      System-changing openhop/WARP routing integration remains an explicit user step:
        sethop status
    EOS
  end

  test do
    assert_match "sethop #{version}", shell_output("#{bin}/sethop version")
  end
end
