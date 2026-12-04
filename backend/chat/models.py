from django.db import models
from users.models import User

# Create your models here.

class Room(models.Model):
    
    name = models.CharField(max_length=100, unique=True,)

    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_rooms",)

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name
    

class RoomMembership(models.Model):

    room = models.ForeignKey(Room, on_delete=models.CASCADE)

    user = models.ForeignKey(User, on_delete=models.CASCADE)

    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["room", "user"],
                name="unique_room_membership",
            )
        ]

    def __str__(self):
        return f"{self.user.username} -> {self.room.name}"
    

class Message(models.Model):
    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="messages",)

    sender = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="messages",)

    content = models.TextField()

    created_at = models.DateTimeField(auto_now_add=True,)

    def __str__(self):
        if self.sender:
            return f"{self.sender.username}: {self.content[:30]}"
        return f"Deleted User: {self.content[:30]}"


class ChatRequest(models.Model):
    sender = models.ForeignKey(User, on_delete=models.CASCADE, related_name="sent_chat_request")

    receiver = models.ForeignKey(User, on_delete=models.CASCADE, related_name="received_chat_request")

    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("ACCEPTED", "Accepted"),
        ("DECLINED", "Declined"),
    ]

    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default="PENDING"
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["sender", "receiver"],
                name = "unique_chat_request",
            )
        ]



#for read recipients 
class MessageReceipt(models.Model):
    message = models.ForeignKey(
        Message,
        on_delete=models.CASCADE,
        related_name="receipts",
    )

    recipient = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="message_receipts",
    )

    delivered_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    read_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["message", "recipient"],
                name="unique_message_recipient_receipt",
            )
        ]

    def __str__(self):
        return f"Message {self.message_id} -> User {self.recipient_id}"


    