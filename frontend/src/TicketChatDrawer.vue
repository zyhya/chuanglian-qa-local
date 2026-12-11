<script setup lang="ts">
import Modal from "./Modal.vue";
import TicketChat from "./TicketChat.vue";
import { formatId, type Space, type Ticket, type TicketRow } from "./tickets";

defineProps<{ space: Space; ticket: Pick<TicketRow, "id" | "title">; demoTicket?: Ticket; personal?: boolean;
  executionAllowed?: boolean }>();
defineEmits<{ close: [] }>();
</script>

<template>
  <Modal title="小测" :subtitle="`${formatId(ticket.id)} · ${ticket.title}`" drawer @close="$emit('close')">
    <TicketChat :space="space" :ticket-id="ticket.id" :demo-ticket="demoTicket" :personal="personal"
      :execution-allowed="executionAllowed" embedded />
  </Modal>
</template>
