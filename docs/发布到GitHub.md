# 将源码发布到 GitHub

打开发布副本 `character-three-views`。这个文件夹的顶层应能看到 `README.md`、`server.py`、`.gitignore` 和 `.env.example`。如果拿到的是 ZIP，先解压到普通文件夹。

1. 登录 GitHub，新建空仓库，按需要选择公开或私有。创建时将 README、.gitignore 和 License 的初始化选项留空。复制仓库的 HTTPS 地址。[新建仓库](https://github.com/new)
2. 在发布副本的文件夹中打开 PowerShell，执行以下命令。最后一条会显示即将发布的文件。

   ```powershell
   git init -b main
   git add .
   git status --short
   ```

3. 创建首次提交。下面的 `Read-Host` 会提示你粘贴刚复制的仓库地址。

   ```powershell
   git commit -m "发布北北工作室源码"
   $repositoryUrl = Read-Host "粘贴 GitHub 仓库的 HTTPS 地址"
   git remote add origin $repositoryUrl
   git push -u origin main
   ```

4. 刷新 GitHub 仓库首页，确认能看到程序目录和中文 README，点开 README 里的模型安装链接。若 Git 提示尚未配置作者，请按提示设置自己的提交名和邮箱，再执行提交与推送。

ZIP 适合直接分发给使用者，也可以作为 GitHub Release 的附件。仓库首页展示的是上面推送的源文件。[GitHub 官方上传说明](https://docs.github.com/en/migrations/importing-source-code/using-the-command-line-to-import-source-code/adding-locally-hosted-code-to-github)
