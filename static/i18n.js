/* YouAreNext language picker: English / Hindi (हिंदी).
 *
 * The app renders English on the server. When the visitor picks Hindi, this
 * script translates visible UI text in place using the dictionary below and
 * keeps dynamically rendered content (queue rows, notices) translated via a
 * MutationObserver. The choice persists in localStorage. Business data such
 * as addresses and service lists is never translated — only exact UI strings
 * and the parameterized patterns at the bottom. Names marked with
 * data-i18n-name (customer and business names) are transliterated into
 * Devanagari script instead — see the transliteration section below.
 */
(() => {
  "use strict";

  const STORAGE_KEY = "smartqueue.lang";

  const HI = {
    // Header and navigation
    "Discover": "खोजें",
    "How it works": "यह कैसे काम करता है",
    "For providers": "प्रदाताओं के लिए",
    "My queue": "मेरी कतार",
    "My queues": "मेरी कतारें",
    "You're not in any queue yet": "आप अभी किसी कतार में नहीं हैं",
    "Join a queue from Discover and it will appear here.": "Discover से कतार में शामिल हों, वह यहाँ दिखेगी।",
    "No visits to rate yet": "अभी रेट करने के लिए कोई विज़िट नहीं है",
    "After a visit is completed, you can rate it here.": "विज़िट पूरी होने के बाद आप उसे यहाँ रेट कर सकते हैं।",
    "REMOVED BY THE SHOP": "दुकान द्वारा हटाया गया",
    "DEQUEUED (NO-SHOW)": "कतार से हटाया गया (अनुपस्थित)",
    "DEQUEUED (DAY ENDED)": "कतार से हटाया गया (दिन समाप्त)",
    "No completed visits yet": "अभी कोई विज़िट पूरी नहीं हुई",
    "Places you finish visiting will appear here.": "जिन जगहों की विज़िट आप पूरी करेंगे, वे यहाँ दिखेंगी।",
    "Nothing removed": "कुछ भी हटाया नहीं गया",
    "Places that remove you from a queue will appear here.": "जो जगहें आपको कतार से हटाएँगी, वे यहाँ दिखेंगी।",
    "Nothing dequeued": "कुछ भी डीक्यू नहीं हुआ",
    "No-shows and day-end dequeues will appear here.": "अनुपस्थिति और दिन-समाप्ति डीक्यू यहाँ दिखेंगे।",
    "Sign out": "साइन आउट",
    "Sign up": "साइन अप",
    "Log in": "लॉग इन",
    "Sign in": "साइन इन",
    "Create account": "खाता बनाएँ",
    "Create an account": "खाता बनाएँ",
    "Customer discovery": "ग्राहक खोज",
    "YouAreNext home": "YouAreNext होम",
    "Administrator": "प्रशासक",
    "Admin": "एडमिन",
    "Administrator sign in": "प्रशासक साइन इन",

    // Hero
    "YOUR NEIGHBORHOOD, IN REAL TIME": "आपका मोहल्ला, रियल टाइम में",
    "Your place in line.": "लाइन में आपकी जगह।",
    "Without the wait.": "बिना इंतज़ार के।",
    "Find a spot in line before you leave. More living, less waiting.": "निकलने से पहले लाइन में अपनी जगह पक्की करें। ज़्यादा जीना, कम इंतज़ार।",
    "Find your place": "अपनी जगह खोजें",
    // How it works
    "HOW IT WORKS": "यह कैसे काम करता है",
    "Your place in line,": "लाइन में आपकी जगह,",
    "without standing in it.": "बिना लाइन में खड़े हुए।",
    "Salons, clinics, cafés, service centers — see live waits near you before you step out.": "सैलून, क्लिनिक, कैफ़े, सेवा केंद्र — घर से निकलने से पहले अपने पास की लाइव प्रतीक्षा देखें।",
    "Pick your services and join in seconds. Estimates use real service times — a 5-minute eyebrow is not a 45-minute facial.": "अपनी सेवाएँ चुनें और कुछ सेकंड में जुड़ें। अनुमान असली सेवा समय पर आधारित हैं — 5 मिनट की आइब्रो, 45 मिनट के फ़ेशियल जैसी नहीं होती।",
    "Arrive right on time": "ठीक समय पर पहुँचें",
    "Follow the queue live and reach just before your turn. The waiting happens on your phone, not in a crowd.": "कतार को लाइव देखें और अपनी बारी से ठीक पहले पहुँचें। इंतज़ार भीड़ में नहीं, आपके फ़ोन पर होता है।",
    "Scan or tap": "स्कैन या टैप करें",
    "Scan the QR at the shop, or join from home.": "दुकान पर QR स्कैन करें, या घर से जुड़ें।",
    "Get your spot": "अपनी जगह पक्की करें",
    "See your number and the live wait time.": "अपना नंबर और लाइव प्रतीक्षा समय देखें।",
    "Relax & track": "आराम करें और देखें",
    "Grab a chai and watch your turn come closer.": "चाय पिएँ और अपनी बारी नज़दीक आते देखें।",
    "It's your turn": "अब आपकी बारी",
    "Walk in when you're called. No standing in line.": "बुलाए जाने पर अंदर जाएँ। लाइन में खड़े होने की ज़रूरत नहीं।",
    // Contact and legal pages
    "SAY HELLO": "नमस्ते कहें",
    "Questions about a queue, your account, or listing your business on YouAreNext? We read every message and reply as quickly as we can.": "किसी कतार, अपने खाते, या YouAreNext पर अपना व्यवसाय जोड़ने के बारे में सवाल? हम हर संदेश पढ़ते हैं और जितनी जल्दी हो सके जवाब देते हैं।",
    "Write to us": "हमें लिखें",
    "Visit us": "हमसे मिलें",
    "For businesses": "व्यवसायों के लिए",
    "Email us at": "हमें ईमेल करें",
    ", or call us at": ", या हमें कॉल करें",
    ". For help with a booking or an account, please include the email address or phone number you used to join the queue, and the name of the business — it helps us find your place in line faster.": ". बुकिंग या खाते में मदद के लिए, कृपया वह ईमेल पता या फ़ोन नंबर शामिल करें जिससे आप कतार में जुड़े थे, और व्यवसाय का नाम — इससे हमें आपकी बारी जल्दी खोजने में मदद मिलती है।",
    "Send us a message": "हमें संदेश भेजें",
    "Message sent": "संदेश भेजा गया",
    "Thank you — we have your message and will reply as quickly as we can.": "धन्यवाद — आपका संदेश हमें मिल गया है और हम जितनी जल्दी हो सके जवाब देंगे।",
    "Message": "संदेश",
    "Send message": "संदेश भेजें",
    "Enter your name.": "अपना नाम लिखें।",
    "Enter a valid email address.": "सही ईमेल पता लिखें।",
    "Enter a valid phone number.": "सही फ़ोन नंबर लिखें।",
    "Enter an email address, a phone number, or both — so we can reply.": "ईमेल पता, फ़ोन नंबर या दोनों लिखें — ताकि हम जवाब दे सकें।",
    "Write a message of at least 5 characters.": "कम से कम 5 अक्षरों का संदेश लिखें।",
    "We could not send your message just now. Please email us at info@youarenext.in instead.": "आपका संदेश अभी नहीं भेजा जा सका। कृपया इसके बजाय हमें info@youarenext.in पर ईमेल करें।",
    "Inquiries": "पूछताछ",
    "Website inquiries": "वेबसाइट पूछताछ",
    "CONTACT FORM": "संपर्क फ़ॉर्म",
    "No inquiries yet.": "अभी कोई पूछताछ नहीं है।",
    "Inquiry deleted.": "पूछताछ हटाई गई।",
    "Delete": "हटाएँ",
    "Visitor": "आगंतुक",
    "Contact us — YouAreNext": "हमसे संपर्क करें — YouAreNext",
    "Privacy & terms — YouAreNext": "गोपनीयता और शर्तें — YouAreNext",

    // Discover
    "THE GOOD STUFF, RIGHT AROUND YOU": "सबसे अच्छी चीज़ें, बिल्कुल आपके आस-पास",
    "Where to next?": "अगली मंज़िल कहाँ?",
    "Search places or services": "स्थान या सेवाएँ खोजें",
    "Try “coffee”, “haircut”, or a place name": "“कॉफ़ी”, “हेयरकट” या किसी जगह का नाम लिखें",
    "Your location": "आपका स्थान",
    "City, state, or ZIP": "शहर, राज्य या ZIP",
    "Show search results": "खोज परिणाम दिखाएँ",
    "Filter providers by category": "श्रेणी के अनुसार प्रदाता फ़िल्टर करें",
    "All services": "सभी सेवाएँ",
    "Salon": "सैलून",
    "Healthcare": "स्वास्थ्य सेवा",
    "Food & drink": "खाना-पीना",
    "Government": "सरकारी",
    "Other": "अन्य",
    "Favorites": "पसंदीदा",
    "Showing places near": "आस-पास के स्थान:",
    "all locations": "सभी स्थान",
    "On your radar": "आपकी नज़र में",
    "Good places, with a little less guesswork.": "अच्छी जगहें, बिना ज़्यादा अंदाज़े के।",
    "All nearby": "आस-पास के सभी",
    "Business contact": "व्यवसाय संपर्क",

    // Queue status and actions
    "YOU’RE BEING SERVED": "आपकी सेवा चल रही है",
    "YOU’RE ON THE LIST": "आप सूची में हैं",
    "You’re on the list.": "आप सूची में हैं।",
    "Your place": "आपकी जगह",
    "Estimated wait": "अनुमानित प्रतीक्षा",
    "estimated wait": "अनुमानित प्रतीक्षा",
    "min": "मिनट",
    "in line": "लाइन में",
    "We’ll keep your place here": "हम आपकी जगह यहाँ सुरक्षित रखेंगे",
    "Leave queue": "कतार छोड़ें",
    "Complete service": "सेवा पूर्ण करें",
    "Join queue": "कतार में शामिल हों",
    "What service do you need?": "आपको कौन-सी सेवा चाहिए?",
    "You can pick more than one": "आप एक से अधिक चुन सकते हैं",
    "You can pick more than one.": "आप एक से अधिक चुन सकते हैं।",
    "Cancel": "रद्द करें",
    "Ad": "विज्ञापन",
    "Advertisement": "विज्ञापन",
    "Advertisements": "विज्ञापन",
    "New advertisement": "नया विज्ञापन",
    "Edit advertisement": "विज्ञापन संपादित करें",
    "Advertisement Name": "विज्ञापन का नाम",
    "Content Type": "सामग्री का प्रकार",
    "File Upload": "फ़ाइल अपलोड",
    "Text Content": "टेक्स्ट सामग्री",
    "Display Duration (seconds)": "प्रदर्शन अवधि (सेकंड)",
    "Service Categories": "सेवा श्रेणियाँ",
    "Placements": "स्थान",
    "Home page": "होम पेज",
    "Start Date": "प्रारंभ तिथि",
    "End Date": "समाप्ति तिथि",
    "Priority": "प्राथमिकता",
    "Active": "सक्रिय",
    "Inactive": "निष्क्रिय",
    "Save advertisement": "विज्ञापन सहेजें",
    "Preview": "पूर्वावलोकन",
    "Allow Advertisements": "विज्ञापनों की अनुमति दें",
    "All statuses": "सभी स्थितियाँ",
    "All categories": "सभी श्रेणियाँ",
    "All types": "सभी प्रकार",
    "No advertisements yet. Create one to show it on the home page or provider dashboards.": "अभी कोई विज्ञापन नहीं है। होम पेज या प्रदाता डैशबोर्ड पर दिखाने के लिए एक बनाएँ।",
    "Placement": "स्थान",
    "Device": "डिवाइस",
    "Desktop": "डेस्कटॉप",
    "Mobile": "मोबाइल",
    "Close preview": "पूर्वावलोकन बंद करें",
    "Current file:": "वर्तमान फ़ाइल:",
    "You’re in line ✓": "आप लाइन में हैं ✓",
    "Queue paused": "कतार रुकी है",
    "Log in to join": "शामिल होने के लिए लॉग इन करें",
    "Open": "खुला",
    "Paused": "रुका हुआ",
    "Queue Paused": "कतार रुकी हुई",
    "Now": "अभी",
    "Serving": "सेवा चल रही है",
    "Service in progress": "सेवा चल रही है",
    "Complete": "पूरा करें",
    "Completed": "पूरा हुआ",
    "COMPLETED": "पूरा हुआ",
    "Next up": "अगला नंबर",
    "Waiting": "प्रतीक्षा में",
    "Start service": "सेवा शुरू करें",
    "Customer": "ग्राहक",
    "Provider": "प्रदाता",
    "No places found just yet": "अभी कोई जगह नहीं मिली",
    "Try another search or choose a different category.": "कोई और खोज आज़माएँ या दूसरी श्रेणी चुनें।",
    "Clear filters": "फ़िल्टर हटाएँ",
    "Add providers to the data store to see them here.": "यहाँ देखने के लिए डेटा स्टोर में प्रदाता जोड़ें।",
    "Live queues.": "लाइव कतारें।",
    "Counts and wait times update as businesses serve their customers.": "जैसे-जैसे व्यवसाय अपने ग्राहकों को सेवा देते हैं, संख्या और प्रतीक्षा समय अपडेट होते रहते हैं।",

    // How it works
    "A BETTER KIND OF WAIT": "इंतज़ार का एक बेहतर तरीका",
    "Make room for": "अपने दिन के लिए",
    "your day.": "जगह बनाएँ।",
    "See nearby services and their current wait, all in one spot.": "आस-पास की सेवाएँ और उनका वर्तमान इंतज़ार, सब एक ही जगह देखें।",
    "Save your spot": "अपनी जगह सुरक्षित करें",
    "Join a virtual queue and get a clear picture of what’s ahead.": "वर्चुअल कतार में शामिल हों और आगे की स्थिति साफ़ देखें।",
    "Arrive when it’s right": "सही समय पर पहुँचें",
    "Spend less time standing around and more time doing your thing.": "खड़े रहकर इंतज़ार में कम, अपने काम में ज़्यादा समय बिताएँ।",

    // Footer
    "Make room for what matters.": "जो ज़रूरी है, उसके लिए जगह बनाएँ।",
    "Less waiting starts here.": "कम इंतज़ार यहीं से शुरू होता है।",
    "Explore": "देखें",
    "Find a service": "सेवा खोजें",
    "For business": "व्यवसाय के लिए",
    "Provider dashboard": "प्रदाता डैशबोर्ड",
    "Say hello": "संपर्क करें",
    "Contact us": "हमसे संपर्क करें",
    "Privacy & terms": "गोपनीयता और शर्तें",
    "© 2026 YouAreNext. Your time is yours.": "© 2026 YouAreNext। आपका समय, आपका है।",
    "Your time is yours.": "आपका समय, आपका है।",
    "Made for the in-between moments.": "बीच के पलों के लिए बनाया गया।",
    "← Back to YouAreNext": "← YouAreNext पर वापस जाएँ",

    // Provider dashboard
    "PROVIDER SPACE": "प्रदाता क्षेत्र",
    "Expand display": "डिस्प्ले बड़ा करें",
    "Collapse display": "डिस्प्ले छोटा करें",
    "Open For Queue": "कतार के लिए खुला है",
    "People in queue": "कतार में लोग",
    "Waiting or in service": "प्रतीक्षा में या सेवा में",
    "Based on your service time": "आपके सेवा समय के आधार पर",
    "Average service": "औसत सेवा समय",
    "Your current estimate": "आपका वर्तमान अनुमान",
    "Service status": "सेवा स्थिति",
    "Customer visibility": "ग्राहक दृश्यता",
    "RIGHT NOW": "अभी",
    "Filter queue services": "कतार सेवाएँ फ़िल्टर करें",
    "In queue": "कतार में",
    "Completed services": "पूरी हुई सेवाएँ",
    "CUSTOMER": "ग्राहक",
    "SERVICE": "सेवा",
    "Filter by service": "सेवा के अनुसार फ़िल्टर करें",
    "View options": "दृश्य विकल्प",
    "Contact": "संपर्क",
    "Wait": "प्रतीक्षा",
    "No customers for this service.": "इस सेवा के लिए कोई ग्राहक नहीं है।",
    "WAIT": "प्रतीक्षा",
    "STATUS / ACTION": "स्थिति / कार्रवाई",
    "No one waiting. Enjoy the breather.": "कोई प्रतीक्षा नहीं कर रहा। आराम कीजिए।",
    "No completed services yet.": "अभी कोई सेवा पूरी नहीं हुई।",
    "customer in your queue": "ग्राहक आपकी कतार में",
    "customers in your queue": "ग्राहक आपकी कतार में",
    "completed service": "सेवा पूरी हुई",
    "completed services": "सेवाएँ पूरी हुईं",
    "Start next": "अगला शुरू करें",
    "CUSTOMER ENTRY": "ग्राहक प्रवेश",
    "Join the queue": "कतार में शामिल हों",
    "How to use": "उपयोग कैसे करें",
    "HOW TO USE": "उपयोग कैसे करें",
    "How YouAreNext works": "YouAreNext कैसे काम करता है",
    "One queue, two sides. Pick yours — mostly pictures, very little reading.": "एक कतार, दो पक्ष। अपना चुनें — ज़्यादातर तस्वीरें, पढ़ना बहुत कम।",
    "For customers": "ग्राहकों के लिए",
    "Join a queue": "कतार से जुड़ें",
    "Find your place": "अपनी जगह खोजें",
    "Search salons, clinics and cafés near you.": "अपने आस-पास के सैलून, क्लीनिक और कैफ़े खोजें।",
    "Tap Join queue and pick your service.": "शामिल होने के लिए दबाएँ और अपनी सेवा चुनें।",
    "Track your turn": "अपनी बारी पर नज़र रखें",
    "At the shop": "दुकान पर",
    "Pick your service": "अपनी सेवा चुनें",
    "Choose one or more services.": "एक या अधिक सेवाएँ चुनें।",
    "Rate your visit": "अपनी विज़िट को रेट करें",
    "After a visit, open Rate & review and tap the stars.": "विज़िट के बाद, Rate & review खोलें और स्टार दबाएँ।",
    "Leave anytime": "कभी भी छोड़ें",
    "Tap Leave queue if your plans change.": "अगर आपकी योजना बदल जाए तो कतार छोड़ने का बटन दबाएँ।",
    "Save favorites": "पसंदीदा सहेजें",
    "Tap the heart on a place to find it faster.": "किसी जगह पर दिल दबाएँ, अगली बार जल्दी मिलेगी।",
    "Set up once": "एक बार सेटअप करें",
    "Register your business": "अपना व्यवसाय रजिस्टर करें",
    "Sign up as a provider with your services.": "अपनी सेवाओं के साथ प्रदाता के रूप में साइन अप करें।",
    "Get approved": "अनुमोदन पाएँ",
    "We check and approve your listing.": "हम आपकी लिस्टिंग जाँचकर अनुमोदित करते हैं।",
    "Add hours & services": "समय और सेवाएँ जोड़ें",
    "Set opening hours and time per service.": "खुलने का समय और हर सेवा का समय तय करें।",
    "Open your queue": "अपनी कतार खोलें",
    "Tap Open For Queue on your dashboard.": "अपने डैशबोर्ड पर 'Open For Queue' दबाएँ।",
    "Run your day": "अपना दिन चलाएँ",
    "Customers join": "ग्राहक जुड़ते हैं",
    "From the app, your QR code, or walk-ins.": "ऐप से, आपके QR कोड से, या सीधे आकर।",
    "One tap calls the next customer.": "एक टैप में अगले ग्राहक को बुलाएँ।",
    "Serve": "सेवा दें",
    "Serve one or many at the same time.": "एक साथ एक या कई ग्राहकों को सेवा दें।",
    "Finish to free the next spot.": "पूरा करें ताकि अगली जगह खाली हो।",
    "Configure in Settings": "सेटिंग में तय करें",
    "Staff serving": "सेवा में कर्मचारी",
    "Settings: how many customers you serve at once.": "Settings: एक साथ कितने ग्राहकों को सेवा देते हैं।",
    "Settings: minutes per service, for better waits.": "Settings: हर सेवा के मिनट, सही प्रतीक्षा के लिए।",
    "Your QR code": "आपका QR कोड",
    "Queue tab: print it for your counter.": "Queue टैब: इसे अपने काउंटर के लिए प्रिंट करें।",
    "Queue tab: add in-person customers yourself.": "Queue टैब: आए हुए ग्राहकों को खुद जोड़ें।",
    "Private listing": "निजी लिस्टिंग",
    "Settings: hide from search, join by QR only.": "Settings: खोज से छिपाएँ, सिर्फ़ QR से जुड़ें।",
    "Reports & reviews": "रिपोर्ट और समीक्षाएँ",
    "Reports tab: your day in numbers and stars.": "Reports टैब: आपका दिन अंकों और सितारों में।",
    "Settings → Your day: open, close and buffer time.": "Settings → आपका दिन: खुलने, बंद होने और बफ़र का समय।",
    "VISIT COMPLETED": "विज़िट पूरी हुई",
    "Rate & review": "रेट करें और समीक्षा करें",
    "Freeze queue": "कतार फ़्रीज़ करें",
    "Unfreeze queue": "कतार अनफ़्रीज़ करें",
    "Close for the day": "दिन के लिए बंद करें",
    "Queue frozen": "कतार फ़्रीज़ है",
    "Queue is frozen — new customers can't join. You're still serving the current queue.": "कतार फ़्रीज़ है — नए ग्राहक नहीं जुड़ सकते। आप मौजूदा कतार को सेवा देते रहें।",
    "This queue is frozen right now. Please try again later.": "यह कतार अभी फ़्रीज़ है। कृपया बाद में फिर कोशिश करें।",
    "You rated this visit": "आपने इस विज़िट को रेट किया",
    "Write a comment (optional)": "टिप्पणी लिखें (वैकल्पिक)",
    "Submit review": "समीक्षा भेजें",
    "Please pick a star rating first.": "कृपया पहले स्टार रेटिंग चुनें।",
    "Thanks for your review!": "आपकी समीक्षा के लिए धन्यवाद!",
    "FEEDBACK": "प्रतिक्रिया",
    "Customer reviews": "ग्राहक समीक्षाएँ",
    "No reviews yet. Customers can rate a visit once it is completed.": "अभी कोई समीक्षा नहीं है। विज़िट पूरी होने पर ग्राहक उसे रेट कर सकते हैं।",
    "Scan to find this listing and join the queue.": "इस लिस्टिंग को खोजने और कतार में शामिल होने के लिए स्कैन करें।",
    "ZIP / PIN code": "ZIP / पिन कोड",
    "Days open": "खुले दिन",
    "Your listing shows these days with your opening and closing times.": "आपकी लिस्टिंग में ये दिन आपके खुलने और बंद होने के समय के साथ दिखते हैं।",
    "Mon": "सोम",
    "Tue": "मंगल",
    "Wed": "बुध",
    "Thu": "गुरु",
    "Fri": "शुक्र",
    "Sat": "शनि",
    "Sun": "रवि",
    "Print QR poster": "QR पोस्टर प्रिंट करें",
    "Scan to join the queue": "कतार में शामिल होने के लिए स्कैन करें",
    "Your queue link": "आपका कतार लिंक",
    "Copy link": "लिंक कॉपी करें",
    "Share…": "साझा करें…",
    "Link copied. Paste it anywhere to share it.": "लिंक कॉपी हो गया। साझा करने के लिए इसे कहीं भी पेस्ट करें।",
    "Couldn't copy the link. Try the Share or WhatsApp button.": "लिंक कॉपी नहीं हो सका। Share या WhatsApp बटन आज़माएँ।",
    "Couldn't copy the link. Try the WhatsApp button.": "लिंक कॉपी नहीं हो सका। WhatsApp बटन आज़माएँ।",
    "Your listing QR code will be available after approval.": "अनुमोदन के बाद आपकी लिस्टिंग का QR कोड उपलब्ध होगा।",
    "YOUR PLACE": "आपकी जगह",
    "Business settings": "व्यवसाय सेटिंग",
    "Update the details customers see on your listing. Queue counts, ratings, and reviews are managed by YouAreNext.": "वे विवरण बदलें जो ग्राहक आपकी लिस्टिंग पर देखते हैं। कतार संख्या, रेटिंग और समीक्षाएँ YouAreNext द्वारा प्रबंधित होती हैं।",
    "No listing photo": "कोई लिस्टिंग फ़ोटो नहीं",
    "Business photo": "व्यवसाय फ़ोटो",
    "Profile photo": "प्रोफ़ाइल फ़ोटो",
    "JPEG, PNG, or WebP; under 5 MB": "JPEG, PNG या WebP; 5 MB से कम",
    "Update business photo": "व्यवसाय फ़ोटो बदलें",
    "Business name": "व्यवसाय का नाम",
    "Category": "श्रेणी",
    "Address": "पता",
    "Country": "देश",
    "State": "राज्य",
    "City": "शहर",
    "Choose a country": "देश चुनें",
    "Choose a state": "राज्य चुनें",
    "Choose a country first": "पहले देश चुनें",
    "Tagline": "टैगलाइन",
    "Short description shown on your public listing (160 characters max)": "आपकी सार्वजनिक लिस्टिंग पर दिखने वाला छोटा विवरण (अधिकतम 160 अक्षर)",
    "Business contact email": "व्यवसाय संपर्क ईमेल",
    "Business contact phone": "व्यवसाय संपर्क फ़ोन",
    "Indian numbers default to +91; use +country code otherwise": "भारतीय नंबरों के लिए डिफ़ॉल्ट +91; अन्यथा +देश कोड लिखें",
    "These details appear on your public business listing.": "ये विवरण आपकी सार्वजनिक व्यवसाय लिस्टिंग पर दिखते हैं।",
    "Services": "सेवाएँ",
    "Comma separated, up to 20 items (60 characters each)": "कॉमा से अलग करें, अधिकतम 20 आइटम (प्रत्येक 60 अक्षर)",
    "Opening hours": "खुलने का समय",
    "Average service time (minutes)": "औसत सेवा समय (मिनट)",
    "Dequeued": "कतार से हटाए गए",
    "Predicted": "अनुमानित",
    "PREDICTED": "अनुमानित",
    "Predicted turn": "अनुमानित बारी",
    "Buffer waitlist": "बफ़र प्रतीक्षा सूची",
    "BUFFER WAITLIST": "बफ़र प्रतीक्षा सूची",
    "Carried over": "पिछले दिन से आए",
    "Remove": "हटाएँ",
    "Restore": "वापस लाएँ",
    "No-show": "नहीं आए",
    "Removed": "हटाया गया",
    "Day ended": "दिन समाप्त",
    "REMOVED": "हटाया गया",
    "No dequeued customers.": "कोई हटाया गया ग्राहक नहीं है।",
    "dequeued customer": "हटाया गया ग्राहक",
    "dequeued customers": "हटाए गए ग्राहक",
    "Refresh": "रिफ़्रेश करें",
    "Walk-in added to the queue.": "वॉक-इन कतार में जोड़ दिया गया है।",
    "Added to the buffer waitlist — today's queue is full.": "बफ़र प्रतीक्षा सूची में जोड़ दिया गया है — आज की कतार भर गई है।",
    "Services report": "सेवाओं की रिपोर्ट",
    "Today": "आज",
    "This week": "इस सप्ताह",
    "This month": "इस महीने",
    "All time": "अब तक का कुल",
    "Customers served": "सेवा पाने वाले ग्राहक",
    "Joined the queue": "कतार में शामिल हुए",
    "No-shows": "नहीं आए",
    "Cleared at day end": "दिन के अंत में हटाए गए",
    "Total service time": "कुल सेवा समय",
    "Average wait": "औसत प्रतीक्षा समय",
    "Activity reports": "गतिविधि रिपोर्ट",
    "Approvals": "स्वीकृतियाँ",
    "Reports": "रिपोर्ट",
    "Queue": "कतार",
    "Walk-ins": "वॉक-इन",
    "Settings": "सेटिंग्स",
    "Business health": "कारोबार की स्थिति",
    "No completed outcomes in this period yet.": "इस अवधि में अभी कोई परिणाम पूरा नहीं हुआ है।",
    "Keep my listing private": "मेरी लिस्टिंग निजी रखें",
    "Hidden from the home page and search. Customers can still join your queue with your QR code or as walk-ins, and you keep full use of your dashboard.": "होम पेज और खोज में नहीं दिखेगी। ग्राहक फिर भी आपके QR कोड से या वॉक-इन के रूप में आपकी कतार में शामिल हो सकते हैं, और आपका डैशबोर्ड पूरी तरह काम करता रहेगा।",
    "Your listing is private, so this QR code is how customers find and join your queue.": "आपकी लिस्टिंग निजी है, इसलिए ग्राहक इसी QR कोड से आपकी कतार खोजकर शामिल होते हैं।",
    "By category": "श्रेणी के अनुसार",
    "By provider": "प्रदाता के अनुसार",
    "Providers": "प्रदाता",
    "Served": "सेवा दी गई",
    "Joined": "शामिल हुए",
    "Avg. wait": "औसत प्रतीक्षा",
    "Avg. service": "औसत सेवा",
    "No activity in this period yet.": "इस अवधि में अभी कोई गतिविधि नहीं है।",
    "Times done": "कितनी बार हुई",
    "Avg. time": "औसत समय",
    "No completed services in this period yet.": "इस अवधि में अभी कोई सेवा पूरी नहीं हुई।",
    "Staff serving at the same time": "एक साथ सेवा देने वाले कर्मचारी",
    "How many customers your team can serve at once — one per staff member, chair, or counter.": "आपकी टीम एक साथ कितने ग्राहकों को सेवा दे सकती है — प्रति कर्मचारी, कुर्सी या काउंटर एक।",
    "Your day": "आपका दिन",
    "Set opening and closing times to switch on daily capacity limits, the buffer waitlist, and end-of-day queue handling.": "दैनिक क्षमता सीमा, बफ़र प्रतीक्षा सूची और दिन के अंत में कतार संभालने की सुविधा चालू करने के लिए खुलने और बंद होने का समय सेट करें।",
    "Opening time": "खुलने का समय",
    "Closing time": "बंद होने का समय",
    "Timezone": "समय क्षेत्र",
    "US Pacific": "अमेरिका प्रशांत",
    "US Eastern": "अमेरिका पूर्वी",
    "London": "लंदन",
    "Daily buffer (minutes)": "दैनिक बफ़र (मिनट)",
    "Extra service time beyond closing we can promise — covers no-shows and overruns. New joins past the limit join the buffer waitlist.": "बंद होने के समय के बाद का अतिरिक्त सेवा समय जो हम दे सकते हैं — नहीं आने वालों और देरी को संभालता है। सीमा के बाद जुड़ने वाले बफ़र प्रतीक्षा सूची में जाते हैं।",
    "Carry yesterday’s waiting customers into the next day": "कल के प्रतीक्षारत ग्राहकों को अगले दिन ले जाएँ",
    "Off: the queue clears at day end and those customers move to the Dequeued tab.": "बंद: दिन के अंत में कतार साफ़ हो जाती है और वे ग्राहक 'कतार से हटाए गए' टैब में चले जाते हैं।",
    "You’re on the buffer waitlist — today’s regular queue is full. The shop will fit you in if time opens up, but a spot today isn’t guaranteed.": "आप बफ़र प्रतीक्षा सूची में हैं — आज की नियमित कतार भर चुकी है। समय मिलने पर दुकान आपको ले लेगी, लेकिन आज जगह की गारंटी नहीं है।",
    "You’re on the buffer waitlist.": "आप बफ़र प्रतीक्षा सूची में हैं।",
    "Today’s regular queue at": "आज की नियमित कतार",
    "is full. The shop will fit you in if time opens up, but a spot today isn’t guaranteed.": "भर चुकी है। समय मिलने पर दुकान आपको ले लेगी, लेकिन आज जगह की गारंटी नहीं है।",
    "Time per service": "प्रत्येक सेवा का समय",
    "Minutes each service takes — used for wait estimates. Blank means the average above.": "प्रत्येक सेवा में लगने वाले मिनट — प्रतीक्षा अनुमान में उपयोग होते हैं। खाली छोड़ने पर ऊपर का औसत समय लागू होगा।",
    "Save settings": "सेटिंग सहेजें",
    "Manage": "प्रबंधित करें",
    "Provider settings": "प्रदाता सेटिंग",
    "Queue & visits": "कतार और विज़िट",
    "Needs attention": "ध्यान आवश्यक",
    "All": "सभी",
    "Listing photo": "लिस्टिंग फ़ोटो",
    "Upload new photo": "नई फ़ोटो अपलोड करें",
    "Remove photo": "फ़ोटो हटाएँ",
    "No photo yet.": "अभी कोई फ़ोटो नहीं है।",
    "No listings match this filter.": "इस फ़िल्टर से कोई लिस्टिंग मेल नहीं खाती।",
    "Choose a photo file first.": "पहले एक फ़ोटो फ़ाइल चुनें।",
    "Remove this listing photo?": "यह लिस्टिंग फ़ोटो हटाएँ?",
    "Settings saved.": "सेटिंग सहेजी गईं।",
    "No visits in this view yet.": "इस दृश्य में अभी कोई विज़िट नहीं है।",
    "Queue status": "कतार स्थिति",
    "Freeze queue (no new joins)": "कतार फ़्रीज़ करें (नई एंट्री नहीं)",
    "Keep listing private": "लिस्टिंग निजी रखें",
    "IN PERSON": "व्यक्तिगत रूप से",
    "Add walk-in": "वॉक-इन जोड़ें",
    "Customer name": "ग्राहक का नाम",
    "Email address": "ईमेल पता",
    "Enter an email, a phone, or both": "ईमेल, फ़ोन या दोनों लिखें",
    "Enter an email, a phone number, or both": "ईमेल, फ़ोन नंबर या दोनों लिखें",
    "Enter an email, a phone number, or both.": "ईमेल, फ़ोन नंबर या दोनों लिखें।",
    "Phone number": "फ़ोन नंबर",
    "Address (optional)": "पता (वैकल्पिक)",
    "Service": "सेवा",
    "General service": "सामान्य सेवा",
    "Add to queue": "कतार में जोड़ें",
    "Walk-ins are paused because this listing was not approved.": "यह लिस्टिंग स्वीकृत नहीं हुई, इसलिए वॉक-इन रुके हुए हैं।",
    "Your QR code is paused because this listing was not approved.": "यह लिस्टिंग स्वीकृत नहीं हुई, इसलिए आपका QR कोड रुका हुआ है।",
    "GETTING STARTED": "शुरुआत करें",
    "Add your services": "अपनी सेवाएँ जोड़ें",
    "Add a photo of your shop": "अपनी दुकान की फ़ोटो जोड़ें",
    "Write a short tagline": "एक छोटी टैगलाइन लिखें",
    "Set opening hours and days": "खुलने का समय और दिन सेट करें",
    "Add a contact phone": "संपर्क फ़ोन जोड़ें",
    "Share your QR code": "अपना QR कोड साझा करें",
    "Serve your first customer": "अपने पहले ग्राहक को सेवा दें",
    "YOUR WEEK": "आपका सप्ताह",
    "Share on WhatsApp": "WhatsApp पर साझा करें",
    "customers served": "ग्राहकों को सेवा दी",
    "join-page views": "जॉइन पेज व्यू",
    "joined by QR": "QR से शामिल हुए",
    "walk-ins added": "वॉक-इन जोड़े गए",
    "new reviews": "नई समीक्षाएँ",
    "of standing in line avoided": "लाइन में खड़े होने से बचे",
    "serving streak": "सेवा की निरंतरता",
    "First customer served": "पहले ग्राहक को सेवा दी",
    "First 5-star review": "पहली 5-स्टार समीक्षा",
    "7-day serving streak": "7 दिन की सेवा निरंतरता",
    "Queue and business settings are saved to your YouAreNext account.": "कतार और व्यवसाय सेटिंग आपके YouAreNext खाते में सहेजी जाती हैं।",
    "Listing pending review": "लिस्टिंग समीक्षा लंबित है",
    "Listing approved": "लिस्टिंग स्वीकृत",
    "Listing rejected": "लिस्टिंग अस्वीकृत",
    "Your queue is live — your QR code and walk-ins work right now. Your listing will appear on the home page once an administrator approves it.": "आपकी कतार लाइव है — आपका QR कोड और वॉक-इन अभी काम कर रहे हैं। प्रशासक की स्वीकृति के बाद आपकी लिस्टिंग होम पेज पर दिखेगी।",
    "Update your listing details, then request another review.": "अपनी लिस्टिंग के विवरण बदलें, फिर दोबारा समीक्षा का अनुरोध करें।",
    "Request another review": "दोबारा समीक्षा का अनुरोध करें",
    "Your listing must be approved first": "पहले आपकी लिस्टिंग स्वीकृत होनी चाहिए",
    "No provider records found.": "कोई प्रदाता रिकॉर्ड नहीं मिला।",
    // Queue reordering: check-in, late demotion, provider upgrade
    "Mark arrived": "आया हुआ चिह्नित करें",
    "Arrived ✓": "आ गए ✓",
    "Moved to end — late": "अंत में भेजा गया — देर से आए",
    "Move up": "आगे बढ़ाएँ",
    "Move": "स्थान बदलें",
    "Undo move": "बदलाव वापस लें",
    "Move down one place": "एक स्थान पीछे करें",
    "Move to end": "अंत में भेजें",
    "Back to waiting": "प्रतीक्षा में वापस भेजें",
    "Restore to queue": "कतार में वापस लाएँ",
    "Moved down by provider": "प्रदाता द्वारा पीछे किया गया",
    "Move undone": "बदलाव वापस लिया गया",
    "Returned to waiting": "प्रतीक्षा में वापस भेजा गया",
    "Restored after completion": "पूर्ण होने के बाद वापस लाया गया",
    "YOUR PROFILE": "आपकी प्रोफ़ाइल",
    "Your name": "आपका नाम",
    "Email address": "ईमेल पता",
    "Phone number": "फ़ोन नंबर",
    "Address (optional)": "पता (वैकल्पिक)",
    "City (optional)": "शहर (वैकल्पिक)",
    "State (optional)": "राज्य (वैकल्पिक)",
    "PIN / ZIP code (optional)": "पिन / ज़िप कोड (वैकल्पिक)",
    "Save profile": "प्रोफ़ाइल सहेजें",
    "Profile saved.": "प्रोफ़ाइल सहेजी गई।",
    "Your details have been updated.": "आपके विवरण अपडेट हो गए हैं।",
    "Keep your name and contact details up to date. Shops see your name when you join their queue.": "अपना नाम और संपर्क विवरण अपडेट रखें। जब आप किसी दुकान की कतार में शामिल होते हैं तो दुकान आपका नाम देखती है।",
    "Keep your name and contact details up to date. Shops see your name when you join their queue. Your business contact details are managed separately in your dashboard settings.": "अपना नाम और संपर्क विवरण अपडेट रखें। जब आप किसी दुकान की कतार में शामिल होते हैं तो दुकान आपका नाम देखती है। आपके व्यवसाय के संपर्क विवरण आपके डैशबोर्ड सेटिंग में अलग से प्रबंधित होते हैं।",
    "Change password": "पासवर्ड बदलें",
    "Add your business": "अपना व्यवसाय जोड़ें",
    "Move to": "कहाँ ले जाएँ",
    "Make next": "अगला बनाएँ",
    "Move up one place": "एक स्थान आगे बढ़ाएँ",
    "Reason": "कारण",
    "Customer arrived — genuine delay": "ग्राहक आ गए — असली देरी थी",
    "Senior citizen / medical": "वरिष्ठ नागरिक / चिकित्सा",
    "Regular customer": "नियमित ग्राहक",
    "Our mistake": "हमारी गलती",
    "Other": "अन्य",
    "Confirm move": "बदलाव पक्का करें",
    "A reason is required and is saved in Reports, so every upgrade has a justification on record.": "कारण देना ज़रूरी है और वह Reports में सहेजा जाता है, ताकि हर आगे बढ़ाने का औचित्य दर्ज रहे।",
    "Queue changes": "कतार में बदलाव",
    "Late customers moved to the end, provider upgrades with their justification, and check-ins.": "देर से आए ग्राहक अंत में भेजे गए, प्रदाता द्वारा आगे बढ़ाए गए ग्राहक उनके औचित्य के साथ, और चेक-इन।",
    "No queue changes in this period yet.": "इस अवधि में अभी कतार में कोई बदलाव नहीं हुआ।",
    "Moved up by provider": "प्रदाता द्वारा आगे बढ़ाया गया",
    "Marked arrived": "आया हुआ चिह्नित किया गया",
    "Arrival mark removed": "आगमन चिह्न हटाया गया",
    "Your turn time passed, so you’ve been moved to the end of the queue. Please check in at the counter when you arrive — the shop can move you up if there’s a good reason.": "आपके बारी का समय निकल गया, इसलिए आपको कतार के अंत में भेज दिया गया है। कृपया आने पर काउंटर पर चेक-इन करें — सही कारण होने पर दुकान आपको आगे बढ़ा सकती है।",
    "You’re checked in. Please wait nearby — the shop knows you’re here.": "आपका चेक-इन हो गया है। कृपया पास में प्रतीक्षा करें — दुकान को पता है कि आप यहाँ हैं।",
    "When you reach the shop, show your token at the counter so they can mark you arrived. If your turn passes and you haven’t checked in, you may be moved to the end of the queue.": "दुकान पर पहुँचकर काउंटर पर अपना टोकन दिखाएँ ताकि वे आपको आया हुआ चिह्नित कर सकें। यदि आपकी बारी निकल जाए और आपने चेक-इन न किया हो, तो आपको कतार के अंत में भेजा जा सकता है।",

    // Admin approvals
    "YOUARENEXT · ADMIN": "YOUARENEXT · एडमिन",
    "Provider approvals": "प्रदाता स्वीकृतियाँ",
    "Review provider listings before they appear in customer discovery.": "ग्राहक खोज में दिखने से पहले प्रदाता लिस्टिंग की समीक्षा करें।",
    "Private admin area": "निजी एडमिन क्षेत्र",
    "Pending review": "समीक्षा लंबित",
    "Awaiting your decision": "आपके निर्णय की प्रतीक्षा है",
    "Approved providers": "स्वीकृत प्रदाता",
    "Visible in discovery": "खोज में दिखाई देते हैं",
    "Total providers": "कुल प्रदाता",
    "All listings": "सभी लिस्टिंग",
    "Avg. wait time": "औसत प्रतीक्षा समय",
    "Across approved providers": "स्वीकृत प्रदाताओं में",
    "MODERATION QUEUE": "मॉडरेशन कतार",
    "Provider listings": "प्रदाता लिस्टिंग",
    "No tagline provided.": "कोई टैगलाइन नहीं दी गई।",
    "No business email": "कोई व्यवसाय ईमेल नहीं",
    "None listed": "कोई सूचीबद्ध नहीं",
    "Review note": "समीक्षा नोट",
    "Optional reason or guidance": "वैकल्पिक कारण या मार्गदर्शन",
    "Approve": "स्वीकृत करें",
    "Reject": "अस्वीकार करें",
    "Pending": "लंबित",
    "Approved": "स्वीकृत",
    "Rejected": "अस्वीकृत",
    "No provider listings to review.": "समीक्षा के लिए कोई प्रदाता लिस्टिंग नहीं है।",

    // Log in
    "WELCOME BACK": "फिर से स्वागत है",
    "Good to see": "आपको फिर से",
    "you again.": "देखकर खुशी हुई।",
    "Sign in to pick up where you left off.": "जहाँ छोड़ा था, वहीं से शुरू करने के लिए साइन इन करें।",
    "Email address or phone number": "ईमेल पता या फ़ोन नंबर",
    "Password": "पासवर्ड",
    "Reset password": "पासवर्ड रीसेट करें",
    "New to YouAreNext?": "YouAreNext पर नए हैं?",

    // Registration
    "WELCOME TO YOUARENEXT": "YOUARENEXT में आपका स्वागत है",
    "Make room for": "अपने दिन के लिए",
    "Create an account to find your place in line or bring your business to YouAreNext.": "लाइन में अपनी जगह पाने या अपने व्यवसाय को YouAreNext पर लाने के लिए खाता बनाएँ।",
    "Your account is ready. Sign in to manage your business or start finding your place in line.": "आपका खाता तैयार है। अपना व्यवसाय प्रबंधित करने या लाइन में अपनी जगह खोजने के लिए साइन इन करें।",
    "Registration complete": "पंजीकरण पूरा हुआ",
    "Your account has been saved. You can now sign in.": "आपका खाता सहेजा गया है। अब आप साइन इन कर सकते हैं।",
    "Log in to YouAreNext": "YouAreNext में लॉग इन करें",
    "Please review your details.": "कृपया अपने विवरण जांचें।",
    "I’m joining as": "मैं इस रूप में शामिल हो रहा हूँ",
    "Find and join queues": "कतारें खोजें और शामिल हों",
    "Service provider": "सेवा प्रदाता",
    "Add your business listing": "अपनी व्यवसाय लिस्टिंग जोड़ें",
    "Your name": "आपका नाम",
    "(optional)": "(वैकल्पिक)",
    "(India is the default country)": "(भारत डिफ़ॉल्ट देश है)",
    "Confirm password": "पासवर्ड की पुष्टि करें",
    "At least 10 characters": "कम से कम 10 अक्षर",
    "Use at least 10 characters.": "कम से कम 10 अक्षरों का उपयोग करें।",
    "JPEG, PNG, or WebP; up to 5 MB. Customer photos are private; provider photos appear on your business card.": "JPEG, PNG या WebP; अधिकतम 5 MB। ग्राहक फ़ोटो निजी रहती हैं; प्रदाता फ़ोटो आपके व्यवसाय कार्ड पर दिखती हैं।",
    "Your selected photo is saved and will be used when you submit this form.": "आपकी चुनी हुई फ़ोटो सहेजी गई है और फ़ॉर्म जमा करने पर उपयोग होगी।",
    "YOUR BUSINESS": "आपका व्यवसाय",
    "Tell customers a little about the place they’ll visit.": "ग्राहकों को उस जगह के बारे में थोड़ा बताएँ जहाँ वे आएँगे।",
    "Add your": "अपना",
    "business.": "व्यवसाय जोड़ें।",
    "Tell customers a little about the place they’ll visit. Your listing appears publicly once it is approved — you can add your shop photo and timings from your dashboard.": "ग्राहकों को उस जगह के बारे में थोड़ा बताएँ जहाँ वे आएँगे। आपकी लिस्टिंग स्वीकृत होने के बाद ही सार्वजनिक दिखेगी — दुकान की फ़ोटो और समय आप अपने डैशबोर्ड से जोड़ सकते हैं।",
    "Add my business": "मेरा व्यवसाय जोड़ें",
    "Back to home": "होम पर वापस",
    "Go to your dashboard": "अपने डैशबोर्ड पर जाएँ",
    "Business category": "व्यवसाय श्रेणी",
    "Choose a category": "श्रेणी चुनें",
    "Business address": "व्यवसाय का पता",
    "(optional, comma-separated)": "(वैकल्पिक, कॉमा से अलग)",
    "By creating an account, you agree to our": "खाता बनाकर, आप हमारी",
    "Privacy & Terms": "गोपनीयता और शर्तों",

    // Password reset
    "ACCOUNT RECOVERY": "खाता पुनर्प्राप्ति",
    "updated.": "बदल गया।",
    "Your password has been changed. You can log in with your new password now.": "आपका पासवर्ड बदल दिया गया है। अब आप अपने नए पासवर्ड से लॉग इन कर सकते हैं।",
    "Return to log in": "लॉग इन पर वापस जाएँ",
    "Reset your": "अपना पासवर्ड",
    "password.": "रीसेट करें।",
    "Enter the email or phone number on your account and your current password, then choose a new password.": "अपने खाते का ईमेल या फ़ोन नंबर और अपना वर्तमान पासवर्ड लिखें, फिर नया पासवर्ड चुनें।",
    "Email or phone number": "ईमेल या फ़ोन नंबर",
    "Current password": "वर्तमान पासवर्ड",
    "Enter the email address or phone number on your account.": "अपने खाते का ईमेल पता या फ़ोन नंबर लिखें।",
    "Email/phone or current password is incorrect.": "ईमेल/फ़ोन या वर्तमान पासवर्ड गलत है।",
    "Use a password between 10 and 128 characters.": "10 से 128 अक्षरों के बीच का पासवर्ड रखें।",
    "The passwords do not match.": "पासवर्ड मेल नहीं खाते।",
    "New password": "नया पासवर्ड",
    "Confirm new password": "नए पासवर्ड की पुष्टि करें",
    "Forgot your current password?": "अपना वर्तमान पासवर्ड भूल गए?",
    "and we will reset it for you — then log in and set your own password here.": "और हम इसे आपके लिए रीसेट कर देंगे — फिर लॉग इन करके यहाँ अपना पासवर्ड खुद सेट कर लें।",
    "Back to log in": "लॉग इन पर वापस",

    // Public walk-in page
    "JOIN THE QUEUE": "कतार में शामिल हों",
    "Add your details to join the queue. Your contact information is shared only with this provider.": "कतार में शामिल होने के लिए अपने विवरण जोड़ें। आपकी संपर्क जानकारी केवल इस प्रदाता के साथ साझा की जाती है।",
    "This provider is not accepting customers right now.": "यह प्रदाता अभी ग्राहक नहीं ले रहा है।",
    "Full name": "पूरा नाम",
    "No sign-up needed. Tap Join queue and we’ll save your place — you’ll get a token number and a private link to watch your turn.": "साइन-अप की ज़रूरत नहीं। कतार में शामिल हों दबाएँ, हम आपकी जगह सुरक्षित रखेंगे — आपको टोकन नंबर और अपनी बारी देखने के लिए एक निजी लिंक मिलेगा।",
    "You’re already in line": "आप पहले से कतार में हैं",
    "See your place": "अपनी जगह देखें",
    "Your name": "आपका नाम",
    "(optional — helps the shop call you)": "(वैकल्पिक — दुकान को आपको बुलाने में मदद मिलती है)",
    "(optional)": "(वैकल्पिक)",
    "Add contact details (optional)": "संपर्क विवरण जोड़ें (वैकल्पिक)",
    "Leave blank for a token number": "टोकन नंबर के लिए खाली छोड़ें",
    "Too many joins from this device right now. Please wait a little, or ask at the counter.": "इस डिवाइस से अभी बहुत ज़्यादा जॉइन हो गए हैं। कृपया थोड़ा इंतज़ार करें, या काउंटर पर पूछें।",

    // Private queue status page
    "YOUR PLACE IN LINE": "कतार में आपकी जगह",
    "IT’S YOUR TURN": "अब आपकी बारी है",
    "Token": "टोकन",
    "People ahead": "आपसे आगे लोग",
    "Find a place": "जगह खोजें",
    "Add another person": "एक और व्यक्ति जोड़ें",
    "Join again": "फिर से शामिल हों",
    "You left the queue.": "आपने कतार छोड़ दी।",
    "Your place has been given to the next person. You can join again anytime.": "आपकी जगह अगले व्यक्ति को दे दी गई है। आप कभी भी फिर से शामिल हो सकते हैं।",
    "This place is no longer active.": "यह जगह अब सक्रिय नहीं है।",
    "The visit may have finished, or the shop may have closed the queue for today. Please check with the shop, or join again.": "विज़िट पूरी हो गई होगी, या दुकान ने आज के लिए कतार बंद कर दी होगी। कृपया दुकान से पूछें, या फिर से शामिल हों।",
    "The shop is ready for you. Please go in": "दुकान आपके लिए तैयार है। कृपया अंदर जाएँ",
    "Tap this only after your service is done, if the shop forgets.": "यह तभी दबाएँ जब आपकी सेवा पूरी हो जाए, अगर दुकान भूल जाए।",
    "Today’s regular queue is full. The shop will fit you in if time opens up, but a spot today isn’t guaranteed.": "आज की सामान्य कतार भर गई है। समय मिलने पर दुकान आपको शामिल करेगी, लेकिन आज जगह की गारंटी नहीं है।",
    "We’ll keep your place. This page updates on its own — keep it open or come back to this link.": "हम आपकी जगह सुरक्षित रखेंगे। यह पेज अपने आप अपडेट होता है — इसे खुला रखें या इस लिंक पर वापस आएँ।",
    "Thank you for visiting. We hope you didn’t have to wait long.": "आने के लिए धन्यवाद। उम्मीद है आपको ज़्यादा इंतज़ार नहीं करना पड़ा।",
    "The shop couldn’t reach you, so this place was closed. Please talk to the shop — they can add you again.": "दुकान आप तक नहीं पहुँच पाई, इसलिए यह जगह बंद कर दी गई। कृपया दुकान से बात करें — वे आपको फिर से जोड़ सकते हैं।",

    // Administrator sign in
    "YOUARENEXT ADMIN": "YOUARENEXT एडमिन",
    "Review provider": "प्रदाता लिस्टिंग की",
    "listings.": "समीक्षा करें।",
    "Sign in to approve or reject businesses before they appear in customer discovery.": "ग्राहक खोज में दिखने से पहले व्यवसायों को स्वीकृत या अस्वीकृत करने के लिए साइन इन करें।",
    "Administrator password": "प्रशासक पासवर्ड",
    "Provider listings require approval.": "प्रदाता लिस्टिंग के लिए स्वीकृति आवश्यक है।",

    // Page titles
    "YouAreNext — Queue Smarter.": "YouAreNext — अब कतार, स्मार्ट तरीक़े से।",
    "Log in — YouAreNext": "लॉग इन — YouAreNext",
    "Create your account — YouAreNext": "अपना खाता बनाएँ — YouAreNext",
    "Reset password — YouAreNext": "पासवर्ड रीसेट करें — YouAreNext",
    "Administrator sign in — YouAreNext": "प्रशासक साइन इन — YouAreNext",
  };

  // Parameterized strings: [pattern, replacement] applied to the trimmed text.
  const PATTERNS = [
    [/^Your shop is (\d+)% ready$/, "आपकी दुकान $1% तैयार है"],
    [/^Last 7 days at (.+)$/, "$1 में पिछले 7 दिन"],
    [/^(\d+) customers served$/, "$1 ग्राहकों को सेवा दी"],
    [/^(\d+) days$/, "$1 दिन"],
    [/^Next milestone: (\d+) customers served — (\d+) of (\d+) done\. Keep going!$/, "अगला पड़ाव: $1 ग्राहकों को सेवा — $3 में से $2 पूरे। लगे रहिए!"],
    [/^Move (.+) up in the queue$/, "$1 को कतार में आगे बढ़ाएँ"],
    [/^Move (.+) in the queue$/, "$1 का कतार में स्थान बदलें"],
    [/^Position (\d+)$/, "स्थान $1"],
    [/^Token (\d+)$/, "टोकन $1"],
    [/^— token (\d+)\.$/, "— टोकन $1।"],
    [/^Walk-in added to the queue\. Token (\d+)\.$/, "वॉक-इन कतार में जोड़ दिया गया है। टोकन $1।"],
    [/^Added to the buffer waitlist — today's queue is full\. Token (\d+)\.$/, "बफ़र प्रतीक्षा सूची में जोड़ दिया गया है — आज की कतार भर गई है। टोकन $1।"],
    [/^~(\d+) min$/, "~$1 मिनट"],
    [/^(\d+) min$/, "$1 मिनट"],
    [/^(\d+) people$/, "$1 लोग"],
    [/^Queue snapshots · (.+)$/, "कतार की झलक · $1"],
    [/^Here’s how things are moving at (.+)\.$/, "$1 में गतिविधियाँ ऐसे चल रही हैं।"],
    [/^Welcome to (.+)$/, "$1 में आपका स्वागत है"],
    [/^Your place at (.+) is saved\.$/, "$1 पर आपकी जगह सुरक्षित है।"],
    [/^Remove (.+) from favorites$/, "$1 को पसंदीदा से हटाएँ"],
    [/^Add (.+) to favorites$/, "$1 को पसंदीदा में जोड़ें"],
    [/^QR code to discover (.+) and join its queue$/, "$1 को खोजने और उसकी कतार में शामिल होने का QR कोड"],
    [/^Current photo for (.+)$/, "$1 की वर्तमान फ़ोटो"],
    [/^Services: (.+) · Hours: (.+)$/, "सेवाएँ: $1 · समय: $2"],
    [/^Review note: (.+)$/, "समीक्षा नोट: $1"],
    [/^Joined (.+)$/, "शामिल हुए: $1"],
    [/^Join (.+)’s queue — YouAreNext$/, "$1 की कतार में शामिल हों — YouAreNext"],
    [/^Join (.+)’s queue\.$/, "$1 की कतार में शामिल हों।"],
    [/^Nothing picked\? We’ll book “(.+)”\.$/, "कुछ नहीं चुना? हम “$1” बुक करेंगे।"],
    [/^Service: (.+)$/, "सेवा: $1"],
    [/^If you pick none, (.+) will be booked\.$/, "यदि आप कुछ नहीं चुनते, तो $1 बुक होगी।"],
  ];

  const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEXTAREA"]);
  const ATTRS = ["placeholder", "title", "aria-label"];

  let current = "en";
  try {
    current = window.localStorage.getItem(STORAGE_KEY) === "hi" ? "hi" : "en";
  } catch (error) {
    current = "en";
  }

  const textOriginals = new Map();
  const attrOriginals = new Map();
  const nameOriginals = new Map();
  let titleOriginal = null;
  let applying = false;

  // ---- Name transliteration (Latin -> Devanagari) ----
  // When Hindi is selected, elements marked data-i18n-name (customer names,
  // business names) are shown in Devanagari. This is a best-effort,
  // rule-based transliteration for Indian names written in Latin letters;
  // text that already contains Devanagari is left unchanged.
  const NAME_CONS = {
    kh: "ख", gh: "घ", ch: "च", chh: "छ", jh: "झ", th: "थ", dh: "ध",
    ph: "फ", bh: "भ", sh: "श",
    k: "क", g: "ग", j: "ज", t: "त", d: "द", n: "न", p: "प", b: "ब",
    m: "म", y: "य", r: "र", l: "ल", v: "व", w: "व", s: "स", h: "ह",
    f: "फ़", q: "क़", x: "क्स", z: "ज़",
  };
  const NAME_CONS_TOKENS = ["chh", "kh", "gh", "ch", "jh", "th", "dh", "ph", "bh", "sh",
    "k", "g", "j", "t", "d", "n", "p", "b", "m", "y", "r", "l", "v", "w", "s", "h", "f", "q", "x", "z", "c"];
  const NAME_VOWEL_TOKENS = ["aa", "ee", "ii", "oo", "uu", "ai", "au", "ou", "a", "e", "i", "o", "u"];
  const NAME_VOWEL_INDEP = { a: "अ", aa: "आ", e: "ए", ee: "ई", i: "इ", ii: "ई", o: "ओ", oo: "ऊ", uu: "ऊ", u: "उ", ai: "ऐ", au: "औ", ou: "औ" };
  const NAME_VOWEL_MATRA = { a: "", aa: "ा", e: "े", ee: "ी", i: "ि", ii: "ी", o: "ो", oo: "ू", uu: "ू", u: "ु", ai: "ै", au: "ौ", ou: "ौ" };
  // A nasal before one of these consonants is written as anusvara (ं):
  // Santosh -> संतोष, Chandra -> चंद्रा. Before semivowels it stays a
  // conjunct: Ananya -> अनन्या.
  const NAME_ANUSVARA_BEFORE = new Set(["k", "kh", "g", "gh", "ch", "chh", "j", "jh",
    "t", "th", "d", "dh", "p", "ph", "b", "bh", "s", "sh"]);
  // Consonants that form a conjunct (virama) before r / y / l:
  // Vikram -> विक्रम, Priya -> प्रिया, Shukla -> शुक्ला. Other consonant
  // pairs keep the inherent vowel: Imran -> इमरान, Gupta -> गुप्ता.
  const NAME_CONJUNCT_FIRST = new Set(["k", "kh", "g", "gh", "ch", "chh", "j", "jh",
    "t", "th", "d", "dh", "n", "p", "ph", "b", "bh", "sh", "s"]);
  // Exact spellings for very common names the rules cannot infer (long
  // vowels and silent letters are not visible in the Latin spelling).
  const NAME_COMMON = {
    rahul: "राहुल", yadav: "यादव", verma: "वर्मा", anand: "आनंद", rani: "रानी",
    ravi: "रवि", shashi: "शशि", bibi: "बीबी", sunil: "सुनील", nair: "नायर",
    iyer: "अय्यर", menon: "मेनन", pillai: "पिल्लई", shetty: "शेट्टी",
    gowda: "गौड़ा", rao: "राव", roy: "रॉय", shaikh: "शेख", sheikh: "शेख",
    krishna: "कृष्ण", vishnu: "विष्णु", saraswati: "सरस्वती", reddy: "रेड्डी",
    malhotra: "मल्होत्रा", chopra: "चोपड़ा", agarwal: "अग्रवाल", arora: "अरोड़ा",
    bhatia: "भाटिया", mohan: "मोहन", kiran: "किरण", kumari: "कुमारी",
    tiwari: "तिवारी", rajesh: "राजेश", ramesh: "रामेश", sita: "सीता",
    kriti: "कृति", alia: "आलिया", bajpayee: "बाजपेयी", shastri: "शास्त्री",
    swati: "स्वाती", aditya: "आदित्य", tripathi: "त्रिपाठी",
    nagarjuna: "नागार्जुन", santosh: "संतोष", bhatt: "भट्ट", prasad: "प्रसाद",
    akhtar: "अख़्तर", ram: "राम", bhakti: "भक्ति", patel: "पटेल",
    sunita: "सुनीता", babu: "बाबू", raja: "राजा", rajan: "राजन",
    shruti: "श्रुति", krishnan: "कृष्णन",
  };
  // Specific two-consonant conjuncts outside the r / y / l pattern:
  // Gupta (pt), Astha (sth), Bhakti (kt), Swati (sw).
  const NAME_CONJUNCT_PAIRS = new Set(["pt", "st", "sth", "kt", "sw"]);
  // "a" before one of these as the final consonant is usually long:
  // Kumar -> कुमार, Khan -> खान. Before other consonants it stays short:
  // Vijay -> विजय, Vikram -> विक्रम, Deepak -> दीपक.
  const NAME_LONG_A_BEFORE = new Set(["r", "n", "l", "s", "sh", "kh", "gh", "th", "dh", "bh", "ch", "jh", "h"]);

  function matchNameToken(word, index, tokens) {
    for (const token of tokens) {
      if (word.startsWith(token, index)) return token;
    }
    return null;
  }

  function transliterateWord(word) {
    if (NAME_COMMON[word]) return NAME_COMMON[word];
    let out = "";
    let i = 0;
    while (i < word.length) {
      if (word.startsWith("ngh", i)) {
        out += "ंह";
        i += 3;
        continue;
      }
      if (word.startsWith("ksh", i)) {
        out += "क्ष";
        i += 3;
        const vowel = matchNameToken(word, i, NAME_VOWEL_TOKENS);
        if (vowel) {
          out += NAME_VOWEL_MATRA[vowel];
          i += vowel.length;
        } else if (i < word.length) {
          out += "्";
        }
        continue;
      }
      const cons = matchNameToken(word, i, NAME_CONS_TOKENS);
      if (cons) {
        const nextCons = matchNameToken(word, i + cons.length, NAME_CONS_TOKENS);
        if ((cons === "n" || cons === "m") && nextCons && NAME_ANUSVARA_BEFORE.has(nextCons)) {
          out += "ं";
          i += cons.length;
          continue;
        }
        const base = cons === "c"
          ? (/[eiy]/.test(word[i + 1] || "") ? "स" : "क")
          : NAME_CONS[cons];
        i += cons.length;
        const vowel = matchNameToken(word, i, NAME_VOWEL_TOKENS);
        if (vowel) {
          let matra = NAME_VOWEL_MATRA[vowel];
          i += vowel.length;
          if (i >= word.length) {
            // A name-final a / i / u is usually long: Gupta -> गुप्ता,
            // Devi -> देवी, Sonu -> सोनू.
            if (vowel === "a") matra = "ा";
            else if (vowel === "i") matra = "ी";
            else if (vowel === "u") matra = "ू";
          } else if (vowel === "a") {
            const lastCons = matchNameToken(word, i, NAME_CONS_TOKENS);
            if (lastCons && i + lastCons.length === word.length && NAME_LONG_A_BEFORE.has(lastCons)) {
              matra = "ा";
            }
          }
          out += base + matra;
        } else if (i >= word.length) {
          out += base;
        } else if (
          cons === "r" || nextCons === cons
          || NAME_CONJUNCT_PAIRS.has(cons + (nextCons || ""))
          || (NAME_CONJUNCT_FIRST.has(cons) && (nextCons === "r" || nextCons === "l"))
          || ((NAME_CONJUNCT_FIRST.has(cons) || cons === "m" || cons === "v") && nextCons === "y")
        ) {
          out += base + "्";
        } else {
          out += base;
        }
        continue;
      }
      const vowel = matchNameToken(word, i, NAME_VOWEL_TOKENS);
      if (vowel) {
        out += NAME_VOWEL_INDEP[vowel];
        i += vowel.length;
        continue;
      }
      out += word[i];
      i += 1;
    }
    return out;
  }

  function transliterateName(text) {
    if (!text || /[ऀ-ॿ]/.test(text)) return text;
    return text
      .split(/(\s+)/)
      .map((part) => (/^[A-Za-z][A-Za-z'’.-]*$/.test(part) ? transliterateWord(part.toLowerCase()) : part))
      .join("");
  }

  function transliterateNameElements(root) {
    if (current !== "hi") return;
    const scope = root && root.nodeType === Node.ELEMENT_NODE ? root : document.body;
    if (!scope) return;
    const elements = [];
    if (scope.matches && scope.matches("[data-i18n-name]")) elements.push(scope);
    if (scope.querySelectorAll) {
      scope.querySelectorAll("[data-i18n-name]").forEach((element) => elements.push(element));
    }
    for (const element of elements) {
      if (!nameOriginals.has(element)) nameOriginals.set(element, element.textContent);
      const converted = transliterateName(nameOriginals.get(element));
      if (converted && converted !== element.textContent) element.textContent = converted;
    }
  }

  function translateString(text) {
    const trimmed = text.trim();
    if (!trimmed) return null;
    let translated = null;
    if (Object.prototype.hasOwnProperty.call(HI, trimmed)) {
      translated = HI[trimmed];
    } else {
      for (const [pattern, replacement] of PATTERNS) {
        if (pattern.test(trimmed)) {
          translated = trimmed.replace(pattern, replacement);
          break;
        }
      }
    }
    if (translated === null || translated === trimmed) return null;
    const start = text.indexOf(trimmed);
    return text.slice(0, start) + translated + text.slice(start + trimmed.length);
  }

  function isSkippable(node) {
    let element = node.nodeType === Node.TEXT_NODE ? node.parentElement : node;
    while (element) {
      if (SKIP_TAGS.has(element.tagName)) return true;
      if (element.classList && element.classList.contains("language-picker-wrap")) return true;
      if (element.hasAttribute && (element.hasAttribute("data-no-i18n") || element.getAttribute("translate") === "no")) return true;
      // Names are transliterated, never dictionary-translated.
      if (element.hasAttribute && element.hasAttribute("data-i18n-name")) return true;
      element = element.parentElement;
    }
    return false;
  }

  function translateTextNode(node) {
    if (!node.nodeValue || isSkippable(node)) return;
    const translated = translateString(node.nodeValue);
    if (translated === null) return;
    if (!textOriginals.has(node)) textOriginals.set(node, node.nodeValue);
    node.nodeValue = translated;
  }

  function translateAttributes(element) {
    if (isSkippable(element)) return;
    for (const attr of ATTRS) {
      const value = element.getAttribute && element.getAttribute(attr);
      if (!value) continue;
      const translated = translateString(value);
      if (translated === null) continue;
      if (!attrOriginals.has(element)) attrOriginals.set(element, {});
      const saved = attrOriginals.get(element);
      if (!(attr in saved)) saved[attr] = value;
      element.setAttribute(attr, translated);
    }
  }

  function translateRoot(root) {
    if (!root) return;
    if (root.nodeType === Node.TEXT_NODE) {
      translateTextNode(root);
      const nameHost = root.parentElement && root.parentElement.closest
        ? root.parentElement.closest("[data-i18n-name]")
        : null;
      if (nameHost) transliterateNameElements(nameHost);
      return;
    }
    if (root.nodeType !== Node.ELEMENT_NODE && root !== document) return;
    const scope = root === document ? document.body : root;
    if (!scope) return;
    if (scope.nodeType === Node.ELEMENT_NODE) translateAttributes(scope);
    const walker = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const node of nodes) translateTextNode(node);
    scope.querySelectorAll("[placeholder], [title], [aria-label]").forEach(translateAttributes);
    transliterateNameElements(scope);
  }

  function restoreOriginals() {
    for (const [node, value] of textOriginals) {
      if (node.isConnected) node.nodeValue = value;
    }
    textOriginals.clear();
    for (const [element, value] of nameOriginals) {
      if (element.isConnected) element.textContent = value;
    }
    nameOriginals.clear();
    for (const [element, saved] of attrOriginals) {
      if (!element.isConnected) continue;
      for (const [attr, value] of Object.entries(saved)) element.setAttribute(attr, value);
    }
    attrOriginals.clear();
    if (titleOriginal !== null) {
      document.title = titleOriginal;
      titleOriginal = null;
    }
  }

  function applyLanguage(language) {
    current = language === "hi" ? "hi" : "en";
    try {
      window.localStorage.setItem(STORAGE_KEY, current);
    } catch (error) {
      /* storage unavailable; the picker still works for this page view */
    }
    document.documentElement.lang = current;
    const picker = document.querySelector(".language-picker");
    if (picker) picker.value = current;
    applying = true;
    try {
      if (current === "hi") {
        if (titleOriginal === null) titleOriginal = document.title;
        const translatedTitle = translateString(document.title);
        if (translatedTitle !== null) document.title = translatedTitle;
        translateRoot(document);
      } else {
        restoreOriginals();
      }
    } finally {
      applying = false;
    }
  }

  function injectPicker() {
    if (document.querySelector(".language-picker")) return;
    const host = document.querySelector(".header-pickers") || document.querySelector(".header-actions") || document.querySelector(".header-inner");
    if (!host) return;
    const wrap = document.createElement("span");
    wrap.className = "language-picker-wrap";
    const select = document.createElement("select");
    select.className = "language-picker";
    select.setAttribute("aria-label", "Language / भाषा चुनें");
    const english = document.createElement("option");
    english.value = "en";
    english.textContent = "English";
    const hindi = document.createElement("option");
    hindi.value = "hi";
    hindi.textContent = "हिंदी (Hindi)";
    select.append(english, hindi);
    select.value = current;
    select.addEventListener("change", () => applyLanguage(select.value));
    wrap.append(select);
    host.append(wrap);
  }

  const observer = new MutationObserver((mutations) => {
    if (current !== "hi" || applying) return;
    applying = true;
    try {
      for (const mutation of mutations) {
        if (mutation.type === "characterData") {
          translateTextNode(mutation.target);
        } else {
          mutation.addedNodes.forEach((node) => translateRoot(node));
        }
      }
    } finally {
      applying = false;
    }
  });

  injectPicker();
  if (document.body) {
    observer.observe(document.body, { subtree: true, childList: true, characterData: true });
  }
  if (current === "hi") applyLanguage("hi");

  window.smartQueueI18n = {
    setLanguage: applyLanguage,
    getLanguage: () => current,
  };
})();
