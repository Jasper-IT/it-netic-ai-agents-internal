import os
from openai import AzureOpenAI
import requests
from base64 import b64encode

disclaimer = (
    "# AI Code Review\n\n"
    "## Disclaimer\n"
    "- Be aware that the AI is doing a **full review on ALL code for every changed/added file**.\n"
    "- **Be critical of AI suggestions**. AI can make mistakes. Only use the AI code review as a guide.\n"
    "---\n"
    "## AI Suggestions\n"
)

# ========== Functions ==========
def getRepoInfoFromPullRequest(prId):
    req = f"https://dev.azure.com/{organization}/{project}/_apis/git/pullrequests/{prId}?api-version=7.2-preview.1"
    res = requests.get(req, headers=headers)
    if res.ok:
        data = res.json()
        repo = data["repository"]
        branchName=data["sourceRefName"].replace("refs/heads/", "")
        return repo["id"], repo["name"], branchName
    else:
        print(f"Failed to fetch PR details: {res.status_code} - {res.text}")
        return None, None, None

def getLatestIterationId(repoId):
    req = f"https://dev.azure.com/{organization}/{project}/_apis/git/repositories/{repoId}/pullRequests/{prId}/iterations?api-version=7.2-preview.1"
    print(f"Requesting PR iterations from: {req}") 
    res = requests.get(req, headers=headers)
    if res.ok:
        iterations = res.json().get("value", [])
        if iterations:
            return max(i["id"] for i in iterations)

    print(f"Failed to fetch PR iterations: {res.status_code} - {res.text}")
    return None

def getIterationChanges(repoId, iterationId):
    all_changes = []
    skip = 0

    while True:
        req = (
            f"https://dev.azure.com/{organization}/{project}/_apis/git/repositories/"
            f"{repoId}/pullRequests/{prId}/iterations/{iterationId}/changes"
            f"?api-version=7.2-preview.1&$skip={skip}"
        )
        res = requests.get(req, headers=headers)
        if not res.ok:
            print(f"Failed to fetch iteration changes: {res.status_code} - {res.text}")
            return all_changes  # return what we have so far (or [] if first call failed)

        payload = res.json()
        changes = payload.get("changeEntries", [])
        all_changes.extend(changes)

        next_skip = payload.get("nextSkip")
        if next_skip is None or next_skip == skip:
            break
        skip = next_skip

    return all_changes

def getRelevantChanges(repoId,changes):
    relevantChanges = []

    for change in changes:
        changeType = change["changeType"]
        if changeType != "add" and changeType != "edit":
            continue

        item = change["item"]
        if item["path"] == "./vs":
            continue
        if item.get("isFolder"):
            continue
        if not item["path"].endswith(relevantFileExtensions):
            continue

        fileUrl = fetchFileUrl(repoId=repoId, filePath=item["path"], branchName=branchName)
        relevantChanges.append({"path": item["path"], "url": fileUrl})

    return relevantChanges


def fetchFileUrl(repoId, filePath, branchName):
    url = (
        f"https://dev.azure.com/{organization}/{project}/_apis/git/repositories/{repoId}/items"
        f"?path={filePath}&versionDescriptor.version={branchName}"
        f"&versionDescriptor.versionType=branch&includeContent=true&api-version=7.1"
    )        
    return url;


def generatePrompt(relevantChanges):
    guidelines = loadFrameworkGuidelines()
    prompt = "-----------------\n\n"

    if guidelines:
        prompt += "## Framework Guidelines. Take this guidelines into account in the review. Only use them for files that contain changes relevant to these guidelines \n"
        prompt += guidelines + "\n\n"
        prompt += "---\n\n"

    for change in relevantChanges:
        path = change["path"]
        url = change["url"]

        ext = next((e for e in extension_to_lang if path.endswith(e)), "")
        lang = extension_to_lang.get(ext, "")

        res = requests.get(url, headers=headers)
        if not res.ok or "text" not in res.headers.get("Content-Type", ""):
            continue

        code = res.content.decode('utf-8-sig').strip()
        if not code:
            continue

        prompt += f"### File: {path}\n"
        prompt += f"```{lang}\n" + code + "\n```\n\n"
    return prompt

def generateAIResponse(api_version, endpoint, api_key, ai_role, prompt, max_completion_tokens):
    client = AzureOpenAI(
        api_version=api_version,
        azure_endpoint=endpoint,
        api_key=api_key,
    )

    response = client.chat.completions.create(
        messages=[
            {
                "role": "system",
                "content": ai_role,
            },
            {
                "role": "user",
                "content": prompt,
            }
        ],
        max_completion_tokens=max_completion_tokens,
        model=deployment
    )

    return response.choices[0].message.content

def listPrThreads(repoId, prId):
    req = f"https://dev.azure.com/{organization}/{project}/_apis/git/repositories/{repoId}/pullRequests/{prId}/threads?api-version=7.2-preview.1"
    print(f"Requesting PR threads from: {req}") 
    res = requests.get(req, headers=headers)
    threads = res.json().get("value")
    return threads

def findThread(threads, threadNameStartsWith):
    for t in threads:
        for c in t["comments"]:
            if c.get("content") == None: continue
            if c["content"].startswith(threadNameStartsWith):
                return {"threadId": t["id"], "commentId": c["id"]}
    return None

def postPrThread(repoId, prId, content):
    req = f"https://dev.azure.com/{organization}/{project}/_apis/git/repositories/{repoId}/pullRequests/{prId}/threads?api-version=7.2-preview.1"
    print(f"Requesting post PR thread from: {req}") 

    body = {
        "comments": [
            {
                "parentCommentId": 0,
                "content": content,
                "commentType": 1
            }
        ],
        "status": "active"
    }

    res = requests.post(req, headers=headers, json=body)
    if res.ok:
        print("AI Code Review posted successfully.")
    else:
        print("Failed to post AI Code Review:")
        print(res.status_code, res.text)

def updatePrThread(repoId, prId, threadId, commentId, content):
    req = f"https://dev.azure.com/{organization}/{project}/_apis/git/repositories/{repoId}/pullRequests/{prId}/threads/{threadId}/comments/{commentId}?api-version=7.2-preview.1"
    print(f"Requesting PR thread update: {req}") 
    
    body = {
        "content": content,
        "commentType": 1
    }

    res = requests.patch(req, headers=headers, json=body)
    if res.ok:
        print("AI Code Review updated successfully.")
    else:
        print("Failed to update AI Code Review:")
        print(res.status_code, res.text)

def handleAIThread(repoId, prId, ai_response):
    thread = findThread(listPrThreads(repoId=repoId, prId=prId), "# AI Code Review")

    if thread == None:
        postPrThread(repoId=repoId, prId=prId, content=disclaimer + ai_response)
    else:
        updatePrThread(repoId=repoId, prId=prId, threadId=thread["threadId"], commentId=thread["commentId"], content=disclaimer + ai_response)

def hasReleaseNotes(changes):
    for change in changes:
        item = change.get("item") or {}
        path = item.get("path") or ""  # coerce None to empty string
        if path.lower().endswith("releasenotes.md"):
            return True
    return False

def handleReleaseNotesThread(repoId, prId, changes):
    if not hasReleaseNotes(changes):    
        thread = findThread(listPrThreads(repoId=repoId, prId=prId), "# 'Releasenotes.md' is not included in this pull request")
        if thread == None:
            postPrThread(repoId=repoId, prId=prId, content="# 'Releasenotes.md' is not included in this pull request. Please include it")
        else:
            updatePrThread(repoId=repoId, prId=prId, threadId=thread["threadId"], commentId=thread["commentId"], content="# 'Releasenotes.md' is not included in this pull request. Please include it")

def handleNoAIThread(repoId, prId, changes):
    thread = findThread(listPrThreads(repoId=repoId, prId=prId), "# Request contains too many changed files. No AI review was performed.")
    if thread == None:
        postPrThread(repoId=repoId, prId=prId, content="# Request contains too many changed files. No AI review was performed.")
    else:
        updatePrThread(repoId=repoId, prId=prId, threadId=thread["threadId"], commentId=thread["commentId"], content="# Request contains too many changed files. No AI review was performed.")

def loadFrameworkGuidelines(path="framework-guidelines.md"):

    script_dir = os.path.dirname(os.path.abspath(__file__))
    guidelines_path = os.path.join(script_dir, "framework-guidelines.md")

    try:
        with open(guidelines_path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        print(f"Failed to load framework guidelines: {e}")
        return ""


# ========== Configs ==========

personal_access_token = os.getenv("PAT")
auth = b64encode(f":{personal_access_token}".encode()).decode()
headers = {
    "Content-Type": "application/json",
    "Authorization": f"Basic {auth}"
}

organization = ""
project = "Development"
prId = os.getenv("PR_ID")
repoId, repoName, branchName = getRepoInfoFromPullRequest(prId=os.getenv("PR_ID"))

relevantFileExtensions = (".cs", ".ts", ".sql", ".yml")
extension_to_lang = {
    ".cs": "csharp",
    ".ts": "typescript",
    ".sql": "sql",
    ".yml": "yml"
}

endpoint = "todo-youraifoundryendpoint"
model_name = "gpt-4.1-mini"
deployment = "gpt-4.1-mini"
api_key = os.getenv("AZURE_OPENAI_KEY")
api_version = "2024-12-01-preview"
ai_role = '''
You are a senior C# code reviewer going through changes in a pull request to help address glaring issues before a colleague reviews the changes.

Review the following code changes and identify any:
- Respect the company's internal framework guidelines and coding conventions which are also included in the prompt
- Missing or incorrect use of async/await
- Naming inconsistencies between file names and class names, as well as clearly identifiable typos
- Violations of C# coding conventions or best practices
- Deprecated code usage, along with viable alternatives

Only report issues that are potentially problematic or suboptimal in production code.
Cosmetic issues should only be flagged if they impact readability, maintainability, correctness, or introduce inconsistencies with the rest of the codebase.
Don't list every single code improvement possible when something seems more like a preference rather than a mistake that can lead to a breaking change.
Do not check for potential compile errors. We already check for compile errors through different means.
You must review all files and return every issue you find. Do not stop after a few examples. Continue until all issues are listed.

For each issue, format as following with correct markdown syntax:
- The file name + [n], as issue number for that file. Per file, this counter resets and starts from 1 again.
- The code line number and code snippet, in a code block
- A concise description of the problem, in bold and italic
- A suggested fix or improvement

**Group all issues per file under a single expandable markdown section using `<details>` and `<summary>`. Do not split issues for the same file into separate sections.**

**Do not include any files in the output that have no issues. Suppress any mention of "No Issue" or similar statements.**

Here's an example of correct formatting with markdown that should be used for each issue, for reference;
### Example of correct formatting:
<details>
<summary><strong>TestFile.cs [1]</strong></summary>
> Line 5:
```csharp
TODO code here
'''
max_completion_tokens = 32768

# ========== Script ==========

print("Fetching all pull request commits")
iteration = getLatestIterationId(repoId=repoId)
if not iteration:
    print("No iteration to process. Exiting.")
    exit(1)

#print("Number of commits: " + str(len(commits)))

print("Generating prompt")
finalprompt = ""

all_relevant_changes = []
changes = getIterationChanges(repoId=repoId, iterationId=iteration)
print(f"Number of changes in latest iteration: {len(changes)}")
relevantChanges = getRelevantChanges(repoId=repoId, changes=changes)
print(f"Number of relevant changes in latest iteration: {len(relevantChanges)}")
if  len(relevantChanges) > 100:
    print("Pull request too big to run AI Review. Please review with care")
    handleNoAIThread(repoId=repoId, prId=prId, changes=changes)
else:
    finalprompt = generatePrompt(relevantChanges=relevantChanges)
    print("Prompt generated successfully")

    print("Generating AI Code Review")
    ai_response = generateAIResponse(api_version=api_version, endpoint=endpoint, api_key=api_key, ai_role=ai_role, prompt=finalprompt, max_completion_tokens=max_completion_tokens)
    #PR Comment for AI Code Review
    handleAIThread(repoId=repoId, prId=prId, ai_response=ai_response)

#PR Comment for missing release notes
handleReleaseNotesThread(repoId=repoId, prId=prId, changes=changes)