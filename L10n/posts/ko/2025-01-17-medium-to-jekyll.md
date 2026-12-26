---
author: ZhgChgLi
categories:
- tools
date: 2025-01-17T00:00:00.000+0000
description: Medium 블로그를 Jekyll로 옮기고 싶다면? 템플릿 저장소 생성부터 GitHub Pages 배포, Medium 글 자동 동기화 설정까지 단계별로 정리한 설치·설정 가이드예요.
image:
  path: /assets/images/zmediumtomarkdown.jpeg
last_modified_at: 2025-01-17T00:00:00.000+0000
render_with_liquid: false
tags:
- meidum
- github
- jekyll
- ruby
- korean
- ai-translation
title: Medium to Jekyll｜설치 및 설정 단계별 가이드
---

# 시작!
[![](https://opengraph.githubassets.com/91a5dd913bf4d51e6b76fbcc7442c845023bdf93cb1a0ce1ac1c8a40d554f781/ZhgChgLi/medium-to-jekyll-starter.github.io)](https://github.com/ZhgChgLi/medium-to-jekyll-starter.github.io)

## 1. 템플릿 저장소로 이동 -> [medium-to-jekyll-starter.github.io](https://github.com/ZhgChgLi/medium-to-jekyll-starter.github.io)

![](/assets/medium-to-jekyll-starter/start-6.png)

오른쪽 위의 「Use this template」->「Create a new repository」를 클릭하세요.

## 2. Create a new repository

![](/assets/medium-to-jekyll-starter/start-2.png)

- Repository name: 보통 `계정명 또는 조직명.github.io`로 하며, 반드시 `*.github.io`로 끝나야 해요.
- GitHub Pages를 사용하려면 반드시 `Public` 저장소여야 해요.

### GitHub Actions 실행 권한 설정
![](/assets/medium-to-jekyll-starter/github-action-permissions.png)

- 저장소를 만든 뒤에는 GitHub의 보안 설정 때문에 저장소 설정에서 GitHub Actions 실행 권한을 직접 활성화해야 해요.

## 3. Create gh-pages branch if needed
![](/assets/medium-to-jekyll-starter/start-3.png)

- 저장소 메인 페이지에서 「`main`」 브랜치 메뉴를 클릭하고 「`gh-pages`」를 입력한 뒤, 브랜치가 없다면 「Create branch `gh-pages` from `main`」을 선택하세요.
- `gh-pages` 브랜치가 이미 있거나, 만들 때 「Sorry, that branch already exists.」가 표시되면 이 단계는 건너뛰어도 돼요.

## 4. Enable Github Pages, Settings -> Pages -> Build and deployment로 이동
![](/assets/medium-to-jekyll-starter/start-4.png)

- 「`gh-pages`」 브랜치를 선택하고 「`Save`」를 클릭해 설정을 저장하세요.

### 첫 배포 실행
![](/assets/medium-to-jekyll-starter/first-deploy.png)

- Repo -> 「Actions」->「Build and Deploy」->「Run workflow」->「Branch: main, Run workflow」

## 5. 모든 배포 작업이 끝날 때까지 기다리기
![](/assets/medium-to-jekyll-starter/start-5.png)

- 🟢 pages build and deployment
- 🟢 Build and Deploy

## 6. 사이트에 접속해 결과 확인하기
> https://`계정명 또는 조직명.github.io`

![](/assets/medium-to-jekyll-starter/done.png)

### Troubleshooting
페이지에 다음 내용만 표시된다면:
```
--- layout: home # Index page ---
```
GitHub Pages 설정이 잘못되었거나 아직 배포 중이거나, 이전 페이지가 캐시된 상태예요. 강력 새로고침을 하거나 시크릿 창에서 페이지를 다시 열어 보세요.

> 첫 배포 성공! 🎉🎉🎉 이어서 Medium 계정 동기화를 설정해 주세요.

---

# Github Repo (Github Actions) 설정
## 1. 해당 Github Repo의 Github Actions 페이지로 이동 -> 「ZMediumToMarkdown」 클릭 -> 「ZMediumToMarkdown.yml」 클릭
![](/assets/medium-to-jekyll-starter/github-1.png)
> https://github.com/{ORG}/{REPO_NAME}/blob/main/.github/workflows/ZMediumToMarkdown.yml
## 2. 오른쪽의 편집 버튼 클릭
![](/assets/medium-to-jekyll-starter/github-2.png)

## 3. Medium 글 자동 동기화 파라미터 설정
![](/assets/medium-to-jekyll-starter/github-3.png)

```yaml
name: ZMediumToMarkdown
on:
  workflow_dispatch:
  schedule:
    - cron: "10 1 15 * *" # Runs at 01:10(UTC), everyday.
    # 자동 동기화 주기를 설정해요
    # ref: https://crontab.guru/

jobs:
  ZMediumToMarkdown:
    runs-on: ubuntu-latest
    steps:
    - name: ZMediumToMarkdown Automatic Bot
      uses: ZhgChgLi/ZMediumToMarkdown@main
      with:
        command: "--cookie_uid ${{ secrets.MEDIUM_COOKIE_UID }} --cookie_sid ${{ secrets.MEDIUM_COOKIE_SID }} -j zhgchgli_test"
        # zhgchgli_test를 본인의 Medium 사용자명으로 바꿔 주세요
        # 예: https://medium.com/@zhgchgli -> zhgchgli
        # ref: https://github.com/ZhgChgLi/ZMediumToMarkdown?tab=readme-ov-file#usage
```

### 접근 권한이 있는 Medium 계정의 Cookies 제공하기
- Paywall(유료 구독) 글이 있다면 반드시 제공해야 해요.
- Medium 글이 일부만 동기화된다면(누락된 글이 있다면) 동기화 중 Medium 방화벽에 차단된 것이므로, 이 경우에도 제공해야 해요.

#### Medium 계정 Cookies MEDIUM_COOKIE_UID & MEDIUM_COOKIE_SID 가져오는 방법:

![](/assets/medium-to-jekyll-starter/github-4.png)
1. 접근 권한이 있는 Medium 계정으로 로그인한 뒤 [Medium 대시보드](https://medium.com/me/stats)로 이동해요.
2. 빈 곳에서 마우스 오른쪽 버튼을 클릭해요.
3. 「Inspect」를 선택해요.
4. Developer Console이 나타나면 「Application」을 선택해요.
5. 「Cookies」->「https://medium.com」을 선택해요.
6. 아래로 스크롤해서 「`sid`」「`uid`」를 찾아요.
7. 두 항목의 값을 더블클릭해서 복사해요.

#### Medium 계정 Cookies를 Github Repo Secrets에 안전하게 저장하기
##### 1. Github Repo Settings -> Secrets and variables -> Actions -> New repository secret으로 이동
![](/assets/medium-to-jekyll-starter/github-5.png)
> https://github.com/{ORG}/{REPO_NAME}/settings/secrets/actions/new
##### 2. New secret - MEDIUM_COOKIE_SID
![](/assets/medium-to-jekyll-starter/github-6.png)
- Name: `MEDIUM_COOKIE_SID`
- Secret: 앞 단계에서 복사한 Medium 계정의 `sid` 값을 붙여 넣어요
##### 3. New secret - MEDIUM_COOKIE_UID
![](/assets/medium-to-jekyll-starter/github-7.png)
- Name: `MEDIUM_COOKIE_UID`
- Secret: 앞 단계에서 복사한 Medium 계정의 `uid` 값을 붙여 넣어요

##### 완료
계정에서 따로 로그아웃하거나 문제가 생기지 않는 한 Cookies는 만료되지 않아요.

동기화 중에 다음 메시지가 나타나고 동기화된 글이 불완전하다면:
```
This post is behind Medium's paywall. You must provide valid Medium Member login cookies to download the full post.
```
Cookies가 만료된 거예요. 위 단계를 따라 다시 설정해 주세요.

## 4. 첫 수동 동기화, Repo -> Github Actions -> 「ZMediumToMarkdown」 클릭 -> 「Enable workflow」 클릭
처음 실행할 때는 직접 한 번 수동으로 동기화해서 설정이 올바른지 확인할 수 있어요.
![](/assets/medium-to-jekyll-starter/github-9.png)

## 5. 글 동기화와 사이트 배포 작업이 끝날 때까지 기다리기
![](/assets/medium-to-jekyll-starter/github-10.png)

다음 세 가지 Actions 작업이 오류 없이 완료될 때까지 기다려요:
- 🟢 ZMediumToMarkdown
- 🟢 pages build and deployment
- 🟢 Build and Deploy

## 6. 페이지를 새로고침해서 결과 확인, Enjoy!

> ⚠️ 주의하세요! 모든 파일 변경은 다음 작업을 실행시켜요:
>
> - 🟢 pages build and deployment
> - 🟢 Build and Deploy
>
> 위 두 배포 작업이 끝나야 사이트 변경 사항이 반영돼요.

---

# Jekyll 사이트 설정

## 사이트 기본 설정
- `./_config.yml`

  `url:`을 본인의 Github Pages 주소로 **꼭 바꿔 주시고**, 그 밖의 사이트 정보도 설정해 주세요.

- 공유 기능 설정: `./_data/share.yml`
- 글 작성자 정보 정의: `./_data/authors.yml`

## 왼쪽 Sidebar 설정
- `./tabs`
- 하단 링크 버튼: `./_data/contact.yml`

## 사이트 하단 및 기타 텍스트 설정
- `./locales/{Lang}.yml` default is `/locales/en.yml`

## 로컬 테스트
1. 환경에 Ruby 3.1 이상 버전이 설치되어 있고 사용 중인지 확인해요
2. `cd ./`
3. `bundle install`
4. `bundle exec jekyll s`
5. [http://127.0.0.1:4000/](http://127.0.0.1:4000/)로 이동해서 결과를 확인해요
6. Press `Ctrl-c` to stop.

*사이트 기본 설정 파일을 수정했다면 다시 실행해야 반영돼요.
