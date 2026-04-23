// Chat endpoint — change to your deployed Cloud Function URL when deploying,
// or leave as localhost for local testing with `python main.py`
const CHAT_ENDPOINT = "http://localhost:5000/chat";
// const CHAT_ENDPOINT = "https://us-central1-ai-travel-assistant-451501.cloudfunctions.net/chatwebhook";

// Handle messages from popup
chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
    if (request.action === 'sendToDialogflow') {
        handleChatRequest(request.message)
            .then(response => {
                console.log('Response:', response);
                sendResponse(response);
            })
            .catch(error => {
                console.error('Error:', error);
                sendResponse({ error: error.message });
            });
        return true; // keep message channel open for async response
    }
});

function extractBookingUrl(text) {
    const urlRegex = /Book here: (https:\/\/www\.google\.com\/travel\/flights[^\s]+)/;
    const match = text.match(urlRegex);
    return match ? match[1] : null;
}

async function handleChatRequest(message) {
    try {
        const response = await fetch(CHAT_ENDPOINT, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ message })
        });

        if (!response.ok) {
            throw new Error(`Chat API error: ${response.status}`);
        }

        const data = await response.json();

        if (data.error && !data.text) {
            throw new Error(data.error);
        }

        const responseText = data.text || "";
        const bookingUrl = extractBookingUrl(responseText);

        // Navigate the active tab to the booking URL if found
        if (bookingUrl) {
            try {
                const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
                if (tabs[0]) {
                    await chrome.tabs.update(tabs[0].id, { url: bookingUrl });
                }
            } catch (error) {
                console.error('Error updating tab URL:', error);
            }
        }

        return {
            text: responseText,
            parameters: data.parameters || {},
            bookingUrl
        };

    } catch (error) {
        console.error('Chat request error:', error);
        throw error;
    }
}
