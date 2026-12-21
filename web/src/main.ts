import { createApp } from "vue";
import "./theme.css";
import App from "./App.vue";
if (location.pathname === "/viewer") {
  import("./Viewer.vue").then(({ default: Viewer }) =>
    createApp(Viewer).mount("#app"),
  );
} else createApp(App).mount("#app");
