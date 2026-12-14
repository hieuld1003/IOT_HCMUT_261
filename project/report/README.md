# IoT Course Project Report (LaTeX)

## 1. Yêu cầu cài đặt cho thành viên nhóm

1. **VS Code** + extension **LaTeX Workshop** (`James-Yu.latex-workshop`).
2. **TeX distribution**:
   - **Windows**: Cài [MiKTeX](https://miktex.org/download) (chọn *Install missing packages on-the-fly: Yes*). Không cần cài Perl vì repo đã kèm sẵn `.vscode/settings.json` cấu hình recipe `XeLaTeX (x2)` và `pdfLaTeX (x2)`.
   - **macOS**: Cài MacTeX (`brew install --cask mactex-no-gui`).
   - **Linux**: `sudo apt install texlive-full` (hoặc `texlive-xetex texlive-lang-vietnamese texlive-fonts-extra`).
3. **Git** để pull/push code chung.

## 2. Cách mở và compile PDF trong VS Code

1. Pull code mới nhất từ GitHub:
   ```bash
   git pull origin main
   ```
2. Mở thư mục gốc `IOT_HCMUT_261` (hoặc mở trực tiếp `IOT_HCMUT_261/project/report`) bằng **VS Code**, rồi mở file `project/report/main.tex`.
3. **Compile PDF**:
   - Nhấn **`Ctrl + S`** (tự động build) hoặc **`Ctrl + Alt + B`** (hoặc nút tam giác xanh ▶ ở góc trên phải).
   - Mặc định dùng recipe **`XeLaTeX (x2)`** (2 lượt để cập nhật Mục lục và số trang). Nếu cần có thể chuyển sang **`pdfLaTeX (x2)`** ở sidebar **TEX** → **Build LaTeX project**.
4. **Xem PDF & SyncTeX**:
   - **`Ctrl + Alt + V`** (hoặc biểu tượng kính lúp 🔍): mở PDF preview cạnh bên.
   - **`Ctrl` + Click** trên PDF: nhảy về đúng dòng code tương ứng trong `main.tex`.

> **Lưu ý khi làm việc với Overleaf**: `main.tex` đã tương thích sẵn cả `pdfLaTeX` (mặc định của Overleaf) lẫn `XeLaTeX`.

## 3. Quy ước Git cho nhóm

- Không push các file sinh ra khi build (`*.pdf`, `*.aux`, `*.log`, `*.toc`, `*.out`, `*.synctex.gz`...) — đã được `.gitignore` tự động bỏ qua.
- Chỉ push `main.tex`, `assets/`, `README.md` và `.vscode/settings.json` (khi có chỉnh cấu hình chung).
- Khi nộp báo cáo cuối kỳ, xuất `main.pdf` và đổi tên thành `[ClassCode]_[GroupCode]_IoTReport.pdf`.
