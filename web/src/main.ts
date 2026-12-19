import { createApp } from "vue";
import App from "./App.vue";
import "./theme.css";
if (location.pathname === "/viewer") {
  import("./Viewer.vue").then(({ default: Viewer }) =>
    createApp(Viewer).mount("#app"),
  );
} else createApp(App).mount("#app");
